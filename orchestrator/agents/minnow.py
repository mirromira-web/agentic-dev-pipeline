"""Ephemeral Minnow worker: executes one rigid graph node in an isolated context & git branch."""

from __future__ import annotations

import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

from orchestrator.config import PipelineConfig
from orchestrator.llm.gemini_client import GeminiClientProtocol, TokenUsage
from orchestrator.llm.zeroshot_adapter import ZeroshotVerifierAdapter, render_zeroshot_plan
from orchestrator.models import (
    DynamicRoleDef,
    GraphNode,
    JudgeVerdict,
    MinnowReceipt,
    NodeStatus,
    VerdictType,
)
from orchestrator.prompt_loader import load_prompt
from orchestrator.state_store import StateStore
from orchestrator.tools import ToolSandbox


@dataclass
class MinnowOutcome:
    """Full execution outcome returned internally for telemetry before shrinking to MinnowReceipt."""

    receipt: MinnowReceipt
    gemini_tokens: TokenUsage
    claude_tokens: TokenUsage
    verdict: JudgeVerdict | None


def _run_git(cwd: Path, args: list[str], check: bool = False) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=check,
    )


class MinnowRunner:
    """Runs one GraphNode end-to-end (Developer -> QA -> Zeroshot/Claude Judge -> Git Delivery)."""

    def __init__(
        self,
        *,
        repo_dir: Path | str,
        config: PipelineConfig,
        gemini: GeminiClientProtocol,
        verifier: ZeroshotVerifierAdapter,
        state_store: StateStore,
        use_git_worktree: bool = True,
        push_to_remote: bool = False,
    ) -> None:
        self.repo_dir = Path(repo_dir).resolve()
        self.config = config
        self.gemini = gemini
        self.verifier = verifier
        self.state_store = state_store
        self.use_git_worktree = use_git_worktree
        self.push_to_remote = push_to_remote

    def _prepare_workspace(self, node_id: str, branch_name: str) -> tuple[Path, bool]:
        if not self.use_git_worktree or not (self.repo_dir / ".git").exists():
            return self.repo_dir, False

        wt_dir = self.repo_dir / ".worktrees" / node_id
        if wt_dir.exists():
            _run_git(self.repo_dir, ["worktree", "remove", "--force", str(wt_dir)])
            shutil.rmtree(wt_dir, ignore_errors=True)
        wt_dir.parent.mkdir(parents=True, exist_ok=True)

        base = self.config.base_branch
        if _run_git(self.repo_dir, ["show-ref", "--verify", f"refs/heads/{base}"]).returncode != 0:
            base = "HEAD"

        res = _run_git(self.repo_dir, ["worktree", "add", "-B", branch_name, str(wt_dir), base])
        if res.returncode != 0:
            return self.repo_dir, False
        return wt_dir, True

    def _cleanup_workspace(self, wt_dir: Path, is_wt: bool) -> None:
        if is_wt:
            _run_git(self.repo_dir, ["worktree", "remove", "--force", str(wt_dir)])
            shutil.rmtree(wt_dir, ignore_errors=True)

    @staticmethod
    def _collect_diff(workdir: Path) -> tuple[str, list[str]]:
        if not (workdir / ".git").exists() and not (workdir.parent / ".git").exists():
            return "", []
        _run_git(workdir, ["add", "-A"])
        diff_res = _run_git(workdir, ["diff", "--cached"])
        files_res = _run_git(workdir, ["diff", "--cached", "--name-only"])
        files = [ln.strip() for ln in files_res.stdout.splitlines() if ln.strip()]
        return diff_res.stdout, files

    def _deliver_git(
        self,
        workdir: Path,
        node: GraphNode,
        branch_name: str,
        verdict: JudgeVerdict,
        iteration_num: int,
    ) -> tuple[str | None, str | None, str | None]:
        if not (workdir / ".git").exists() and not (workdir.parent / ".git").exists():
            return None, None, None

        if _run_git(workdir, ["config", "user.name"]).returncode != 0:
            _run_git(workdir, ["config", "user.name", "Agentic Pipeline"])
        if _run_git(workdir, ["config", "user.email"]).returncode != 0:
            _run_git(workdir, ["config", "user.email", "pipeline@users.noreply.github.com"])

        _run_git(workdir, ["add", "-A"])
        if _run_git(workdir, ["diff", "--cached", "--quiet"]).returncode != 0:
            _run_git(
                workdir,
                [
                    "commit",
                    "-m",
                    f"feat({node.module_id}): {node.title} [judge:{verdict.score}/100]",
                ],
            )
        commit_sha = _run_git(workdir, ["rev-parse", "--short", "HEAD"]).stdout.strip() or None
        tag_name = f"iter-{iteration_num:03d}-{node.id}"

        if self.push_to_remote:
            _run_git(workdir, ["push", "-u", "origin", branch_name])

        if self.config.execution.auto_merge_on_approve:
            # Fast-forward or merge into base_branch locally when safe
            cur_branch = _run_git(self.repo_dir, ["rev-parse", "--abbrev-ref", "HEAD"]).stdout.strip()
            if cur_branch == self.config.base_branch:
                _run_git(
                    self.repo_dir,
                    ["merge", "--no-ff", branch_name, "-m", f"merge: {node.id} (Judge {verdict.score}/100)"],
                )
            _run_git(self.repo_dir, ["tag", "-f", tag_name])
            if self.push_to_remote:
                _run_git(self.repo_dir, ["push", "origin", self.config.base_branch])
                _run_git(self.repo_dir, ["push", "origin", tag_name, "--force"])

        return commit_sha, tag_name, None

    def execute_node(
        self,
        *,
        node: GraphNode,
        role: DynamicRoleDef,
        qa_role: DynamicRoleDef | None,
        worker_instance: str,
        iteration_num: int,
        on_stage: callable | None = None,
    ) -> MinnowOutcome:
        """Execute a single GraphNode with clean isolated context, QA gate, and Judge loop."""
        branch_name = f"feat/{node.module_id}/{node.id}"
        workdir, is_wt = self._prepare_workspace(node.id, branch_name)

        spec_path = self.repo_dir / "specs" / f"SPEC-{node.module_id}.md"
        spec_md = spec_path.read_text(encoding="utf-8") if spec_path.exists() else f"# Spec {node.module_id}"
        plan_path = self.repo_dir / ".zeroshot" / "plans" / f"{node.id}.md"
        zeroshot_plan_md = (
            plan_path.read_text(encoding="utf-8")
            if plan_path.exists()
            else render_zeroshot_plan(node)
        )
        role_prompt_path = self.repo_dir / role.prompt_file
        role_prompt = (
            role_prompt_path.read_text(encoding="utf-8")
            if role_prompt_path.exists()
            else f"You are {role.title}."
        )
        qa_prompt = load_prompt(
            self.repo_dir,
            "qa_engineer.md",
            fallback="Run tests and report exact output.",
        )

        sandbox = ToolSandbox(root_dir=workdir, allowed_paths=role.allowed_paths)
        total_gemini = TokenUsage()
        total_claude = TokenUsage()
        last_verdict: JudgeVerdict | None = None
        feedback_from_prev_attempt = ""
        commit_sha: str | None = None
        tag_name: str | None = None
        pr_url: str | None = None
        final_status = NodeStatus.BLOCKED
        diff_summary = ""

        try:
            for attempt in range(1, self.config.execution.max_retries + 1):
                if on_stage:
                    on_stage(node.id, "developer", attempt)

                dev_prompt = (
                    f"## Assigned Graph Node: `{node.id}` — {node.title}\n"
                    f"Module: `{node.module_id}` | Layer: `{node.layer.value}` | Attempt: {attempt}\n\n"
                    f"### Task\n{node.description}\n\n"
                    f"### Zeroshot Acceptance Criteria\n{zeroshot_plan_md}\n\n"
                    f"### Module Specification\n{spec_md[:16000]}\n"
                )
                if feedback_from_prev_attempt:
                    dev_prompt += (
                        f"\n### Blocking Feedback from Previous Attempt (MUST FIX)\n"
                        f"{feedback_from_prev_attempt}\n"
                    )

                dev_res = self.gemini.run_agent_with_tools(
                    model=role.model,
                    system_prompt=role_prompt,
                    user_prompt=dev_prompt,
                    sandbox=sandbox,
                    max_steps=self.config.execution.worker_max_steps,
                )
                total_gemini.input_tokens += dev_res.tokens.input_tokens
                total_gemini.output_tokens += dev_res.tokens.output_tokens

                # QA Gate before spending Claude Judge budget
                if on_stage:
                    on_stage(node.id, "qa_engineer", attempt)

                shell_res = sandbox.run_shell(node.verify_cmd)
                qa_passed = int(shell_res.get("returncode", 1)) == 0
                qa_report = (
                    f"Command: {node.verify_cmd}\n"
                    f"Return code: {shell_res.get('returncode')}\n"
                    f"STDOUT:\n{shell_res.get('stdout', '')}\n"
                    f"STDERR:\n{shell_res.get('stderr', '')}"
                )

                if not qa_passed and qa_role is not None:
                    qa_res = self.gemini.run_agent_with_tools(
                        model=qa_role.model,
                        system_prompt=qa_prompt,
                        user_prompt=(
                            f"Verify command `{node.verify_cmd}` failed for `{node.id}`.\n"
                            f"Output:\n{qa_report[:6000]}\n\n"
                            "Diagnose the root cause (or add missing test fixtures if needed) and re-run."
                        ),
                        sandbox=ToolSandbox(root_dir=workdir, allowed_paths=qa_role.allowed_paths),
                        max_steps=6,
                    )
                    total_gemini.input_tokens += qa_res.tokens.input_tokens
                    total_gemini.output_tokens += qa_res.tokens.output_tokens
                    shell_res = sandbox.run_shell(node.verify_cmd)
                    qa_passed = int(shell_res.get("returncode", 1)) == 0
                    qa_report = (
                        f"Command: {node.verify_cmd}\n"
                        f"Return code: {shell_res.get('returncode')}\n"
                        f"QA Analysis: {qa_res.summary}\n"
                        f"STDOUT:\n{shell_res.get('stdout', '')}\n"
                        f"STDERR:\n{shell_res.get('stderr', '')}"
                    )

                if not qa_passed:
                    feedback_from_prev_attempt = f"QA checks failed:\n{qa_report[:3000]}"
                    continue

                # Independent Zeroshot / Claude Judge verification (STRICTLY ISOLATED CONTEXT)
                if on_stage:
                    on_stage(node.id, "judge", attempt)

                git_diff, changed_files = self._collect_diff(workdir)
                verdict, c_usage = self.verifier.verify_node(
                    node=node,
                    spec_md=spec_md,
                    zeroshot_plan_md=zeroshot_plan_md,
                    git_diff=git_diff or dev_res.summary,
                    qa_report=qa_report,
                    changed_files=changed_files or node.artifact_paths,
                    attempt=attempt,
                )
                total_claude.input_tokens += c_usage.input_tokens
                total_claude.output_tokens += c_usage.output_tokens
                last_verdict = verdict
                self.state_store.save_review(node.id, attempt, verdict)

                if verdict.verdict == VerdictType.APPROVE:
                    commit_sha, tag_name, pr_url = self._deliver_git(
                        workdir, node, branch_name, verdict, iteration_num
                    )
                    final_status = NodeStatus.DONE
                    diff_summary = (
                        f"Approved ({verdict.score}/100) via {verdict.verifier_engine}. "
                        f"{verdict.summary}"
                    )[: self.config.orchestrator_context.max_receipt_chars]
                    break

                if verdict.verdict == VerdictType.ESCALATE:
                    final_status = NodeStatus.BLOCKED
                    diff_summary = (
                        f"Escalated by Judge: {'; '.join(verdict.blocking_issues)}"
                    )[: self.config.orchestrator_context.max_receipt_chars]
                    break

                # CHANGES_REQUESTED
                feedback_from_prev_attempt = (
                    f"Judge score {verdict.score}/100. Blocking issues:\n- "
                    + "\n- ".join(verdict.blocking_issues or [verdict.summary])
                )
                diff_summary = feedback_from_prev_attempt[: self.config.orchestrator_context.max_receipt_chars]

            receipt = MinnowReceipt(
                node_id=node.id,
                role_id=role.role_id,
                worker_instance=worker_instance,
                status=final_status,
                commit_sha=commit_sha,
                branch=branch_name,
                pr_url=pr_url,
                tag=tag_name,
                diff_summary=diff_summary or "Retries exhausted without approval.",
                test_passed=(final_status == NodeStatus.DONE),
                judge_verdict=last_verdict.verdict if last_verdict else None,
                judge_score=last_verdict.score if last_verdict else None,
                tokens_used=total_gemini.total_tokens + total_claude.total_tokens,
                attempt=last_verdict.attempt if last_verdict else self.config.execution.max_retries,
            )
            return MinnowOutcome(
                receipt=receipt,
                gemini_tokens=total_gemini,
                claude_tokens=total_claude,
                verdict=last_verdict,
            )
        finally:
            self._cleanup_workspace(workdir, is_wt)
