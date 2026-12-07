"""Zeroshot integration: generates zeroshot.plan/v1 files, graph/runtime configs, and runs verification."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

from orchestrator.config import VerificationConfig
from orchestrator.llm.claude_judge import ClaudeJudgeProtocol
from orchestrator.llm.gemini_client import TokenUsage
from orchestrator.models import (
    CriterionResult,
    GraphNode,
    JudgeVerdict,
    ProjectGraph,
    TeamRoster,
    VerdictType,
)


def render_zeroshot_plan(node: GraphNode) -> str:
    """Render a GraphNode into Zeroshot's canonical `.zeroshot/plans/<id>.md` format."""
    deps_line = f"depends_on: {json.dumps(node.depends_on)}\n" if node.depends_on else ""
    ac_lines = []
    for ac in node.acceptance_criteria:
        prefix = "Check (manual):" if ac.manual else "Check:"
        ac_lines.append(f"- **{ac.id}** {ac.statement} {prefix} {ac.check}")
    if not ac_lines:
        ac_lines.append(
            f"- **AC-1** {node.title} meets module spec contracts. Check: `{node.verify_cmd}`"
        )

    artifacts = "\n".join(f"- `{p}`" for p in node.artifact_paths) or "- Module workspace files"
    return (
        f"---\n"
        f"schema: zeroshot.plan/v1\n"
        f"id: {node.id}\n"
        f"title: {node.title}\n"
        f"status: ready\n"
        f"owner: user\n"
        f"{deps_line}"
        f"---\n\n"
        f"# {node.title}\n\n"
        f"## Goal\n\n{node.description}\n\n"
        f"## Context\n\n"
        f"- Module: `{node.module_id}` (layer: `{node.layer.value}`)\n"
        f"{artifacts}\n\n"
        f"## Acceptance criteria\n\n"
        + "\n".join(ac_lines)
        + "\n\n## Constraints\n\n"
        f"- Respect boundaries in `specs/SPEC-{node.module_id}.md`.\n"
        f"- Do not modify unrelated modules or skip failing tests.\n"
    )


def write_zeroshot_artifacts(
    repo_dir: Path | str,
    graph: ProjectGraph,
    roster: TeamRoster | None = None,
    base_branch: str = "main",
) -> dict[str, Path]:
    """Write `.zeroshot/plans/*.md`, stack manifest, `graph.json`, and `runtime.json`."""
    root = Path(repo_dir)
    zs_dir = root / ".zeroshot"
    plans_dir = zs_dir / "plans"
    plans_dir.mkdir(parents=True, exist_ok=True)
    gitignore = plans_dir / ".gitignore"
    if not gitignore.exists():
        gitignore.write_text("# Keep tracked plans visible for CI Zeroshot verification\n", encoding="utf-8")

    created: dict[str, Path] = {}
    runs: dict[str, dict[str, object]] = {}

    for node in graph.nodes:
        plan_path = plans_dir / f"{node.id}.md"
        plan_text = render_zeroshot_plan(node)
        plan_path.write_text(plan_text, encoding="utf-8")
        created[f"plan:{node.id}"] = plan_path

        entry: dict[str, object] = {"input": {"task": plan_text}}
        if node.depends_on:
            entry["needs"] = list(node.depends_on)
        runs[node.id] = entry

    stack_path = plans_dir / f"{graph.project_name}.stack.json"
    stack_payload = {
        "schema": "zeroshot.stack/v1",
        "title": f"{graph.project_name} Execution DAG",
        "delivery": "merge",
        "source": {"repository": graph.project_name, "branch": base_branch},
        "profile": "local:app-factory-cross-vendor",
        "runs": runs,
    }
    stack_path.write_text(json.dumps(stack_payload, indent=2), encoding="utf-8")
    created["stack"] = stack_path

    # Export cross-vendor Zeroshot runtime & verification graph metadata
    judge_model = roster.judge.model if roster else "claude-sonnet-4-5"
    worker_model = (
        roster.roles[0].model if (roster and roster.roles) else "gemini-2.5-pro"
    )
    runtime_path = zs_dir / "runtime.json"
    runtime_payload = {
        "schema": "app-factory.zeroshot-runtime/v1",
        "worker": {
            "harness": "gemini",
            "provider": "google",
            "model": worker_model,
            "sessionScope": "node_instance",
        },
        "verifier": {
            "harness": "claude",
            "provider": "anthropic",
            "model": judge_model,
            "isolatedContext": True,
        },
    }
    runtime_path.write_text(json.dumps(runtime_payload, indent=2), encoding="utf-8")
    created["runtime"] = runtime_path

    graph_path = zs_dir / "graph.json"
    graph_payload = {
        "schema": "app-factory.zeroshot-graph/v1",
        "template_base": "software-change",
        "delivery": "pr",
        "nodes": [n.model_dump(mode="json") for n in graph.nodes],
        "verification_contract": {
            "isolated_verifier": True,
            "verifier_model": judge_model,
            "required_evidence": ["git_diff", "qa_report", "acceptance_criteria"],
        },
    }
    graph_path.write_text(json.dumps(graph_payload, indent=2), encoding="utf-8")
    created["graph"] = graph_path
    return created


class ZeroshotVerifierAdapter:
    """Runs Zeroshot CLI verification when available and falls back cleanly to isolated Claude Judge."""

    def __init__(
        self,
        verification_cfg: VerificationConfig,
        claude_judge: ClaudeJudgeProtocol,
        judge_model: str,
        judge_system_prompt: str,
        repo_dir: Path | str,
    ) -> None:
        self.cfg = verification_cfg
        self.claude_judge = claude_judge
        self.judge_model = judge_model
        self.judge_system_prompt = judge_system_prompt
        self.repo_dir = Path(repo_dir)

    @staticmethod
    def is_zeroshot_cli_available() -> bool:
        return shutil.which("zeroshot") is not None

    def _try_zeroshot_cli(
        self,
        *,
        node: GraphNode,
        zeroshot_plan_md: str,
        qa_report: str,
        attempt: int,
    ) -> JudgeVerdict | None:
        """Invoke Zeroshot CLI review in local --delivery none mode if configured.

        Returns None if Zeroshot harness/login is unavailable in the current runner
        so the pipeline can fall back cleanly to isolated Claude Judge.
        """
        if not self.is_zeroshot_cli_available():
            return None

        zs_tmp = self.repo_dir / ".zeroshot" / "runs"
        zs_tmp.mkdir(parents=True, exist_ok=True)
        input_file = zs_tmp / f"{node.id}-input.json"
        runtime_file = zs_tmp / f"{node.id}-runtime.json"

        task_prompt = (
            f"Verify node `{node.id}` against its Acceptance Criteria and QA output.\n\n"
            f"{zeroshot_plan_md}\n\nQA Report:\n{qa_report[:4000]}"
        )
        input_file.write_text(json.dumps({"task": task_prompt}), encoding="utf-8")
        runtime_file.write_text(
            json.dumps(
                {
                    "harness": "claude",
                    "provider": "anthropic",
                    "model": self.judge_model,
                    "effort": "high",
                }
            ),
            encoding="utf-8",
        )

        # Validate-only first to verify harness availability without blocking indefinitely
        cmd = [
            "zeroshot",
            "run",
            "--title",
            f"Verify {node.id} attempt {attempt}",
            "--template",
            "code-review",
            "--delivery",
            "none",
            "--input",
            str(input_file),
            "--uniform-runtime-config",
            str(runtime_file),
            "--cwd",
            str(self.repo_dir),
            "--validate-only",
        ]
        try:
            res = subprocess.run(
                cmd,
                cwd=str(self.repo_dir),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=30,
            )
            if res.returncode != 0:
                return None
            # When Zeroshot validates cleanly and is explicitly requested, try real run
            run_cmd = [c for c in cmd if c != "--validate-only"]
            run_res = subprocess.run(
                run_cmd,
                cwd=str(self.repo_dir),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=180,
            )
            if run_res.returncode != 0:
                return None
            stdout = run_res.stdout.strip()
            passed = "REJECT" not in stdout.upper() and "FAIL" not in stdout.upper()
            return JudgeVerdict(
                verdict=VerdictType.APPROVE if passed else VerdictType.CHANGES_REQUESTED,
                score=92 if passed else 55,
                summary=f"Zeroshot CLI verification completed: {stdout[-400:]}",
                criteria_results=[
                    CriterionResult(
                        id=ac.id,
                        passed=passed,
                        evidence="Verified via zeroshot CLI run",
                    )
                    for ac in node.acceptance_criteria
                ],
                blocking_issues=[] if passed else [stdout[-400:]],
                suggestions=[],
                verifier_engine="zeroshot_cli",
                model=self.judge_model,
                attempt=attempt,
            )
        except (OSError, subprocess.TimeoutExpired):
            return None

    def verify_node(
        self,
        *,
        node: GraphNode,
        spec_md: str,
        zeroshot_plan_md: str,
        git_diff: str,
        qa_report: str,
        changed_files: list[str],
        attempt: int,
    ) -> tuple[JudgeVerdict, TokenUsage]:
        """Verify node via Zeroshot CLI or isolated Claude Judge contract."""
        if self.cfg.verifier_mode == "zeroshot_cli":
            zs_verdict = self._try_zeroshot_cli(
                node=node,
                zeroshot_plan_md=zeroshot_plan_md,
                qa_report=qa_report,
                attempt=attempt,
            )
            if zs_verdict is not None:
                return zs_verdict, TokenUsage()
            if not self.cfg.fallback_to_claude_direct:
                raise RuntimeError(
                    "Zeroshot CLI verification failed/unavailable and fallback_to_claude_direct=false"
                )

        verdict, usage = self.claude_judge.judge_node(
            model=self.judge_model,
            node=node,
            spec_md=spec_md,
            zeroshot_plan_md=zeroshot_plan_md,
            git_diff=git_diff,
            qa_report=qa_report,
            changed_files=changed_files,
            attempt=attempt,
            system_prompt=self.judge_system_prompt,
        )
        engine_tag = (
            "claude_direct_fallback"
            if self.cfg.verifier_mode == "zeroshot_cli"
            else "claude_direct"
        )
        verdict = verdict.model_copy(update={"verifier_engine": engine_tag})
        if (
            verdict.verdict == VerdictType.APPROVE
            and verdict.score < self.cfg.min_approve_score
        ):
            verdict = verdict.model_copy(
                update={
                    "verdict": VerdictType.CHANGES_REQUESTED,
                    "blocking_issues": verdict.blocking_issues
                    + [
                        f"Score {verdict.score} is below min_approve_score={self.cfg.min_approve_score}."
                    ],
                }
            )
        return verdict, usage
