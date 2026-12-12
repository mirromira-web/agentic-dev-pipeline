"""Typer CLI entrypoint for the Autonomous Spec-Driven Agentic Dev Pipeline."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path

import typer
from rich.console import Console
from rich.table import Table

from orchestrator.agents.bones_pipeline import run_bones_phase
from orchestrator.agents.elephant import (
    ElephantOrchestrator,
    open_rollover_antigravity_chat,
    read_antigravity_transcript_tokens,
)
from orchestrator.agents.minnow import MinnowRunner
from orchestrator.agents.spec_pipeline import (
    approve_spec,
    run_grill_round,
    run_soul_final_claude_audit,
    run_spec_phase,
)
from orchestrator.config import load_config
from orchestrator.context_guard import ContextWindowGuard
from orchestrator.llm.claude_judge import create_judge_client
from orchestrator.llm.gemini_client import GeminiClient
from orchestrator.llm.zeroshot_adapter import ZeroshotVerifierAdapter
from orchestrator.models import NodeStatus, OrchestratorPhase, PipelineEvent, VerdictType, utc_now_iso
from orchestrator.prompt_loader import load_prompt
from orchestrator.state_store import StateStore, sync_to_state_branch

app = typer.Typer(help="Autonomous Spec-Driven Agentic Dev Pipeline (App Factory)")
console = Console()


def _state_dir(repo_dir: Path) -> Path:
    return repo_dir / ".pipeline-state"


@app.command()
def grill(
    idea: str = typer.Option(..., "--idea", help="Application idea to grill via design-tree rounds"),
    repo_dir: Path = typer.Option(Path("."), "--repo-dir"),
    max_rounds: int = typer.Option(6, "--max-rounds"),
) -> None:
    """Phase 1A (Soul): Interactive Matt Pocock design-tree grilling -> specs/GRILL_NOTES.md."""
    cfg = load_config(repo_dir / "pipeline.config.yaml")
    gemini = GeminiClient()
    transcript: list[tuple[str, str]] = []

    for round_idx in range(1, max_rounds + 1):
        round_output, _ = run_grill_round(
            idea=idea,
            transcript=transcript,
            repo_dir=repo_dir,
            config=cfg,
            gemini=gemini,
        )
        console.print(f"\n[bold cyan]=== Grill Round {round_idx} ===[/bold cyan]\n{round_output}")
        if round_idx == max_rounds:
            break
        answer = typer.prompt("\nYour answers (or type 'done' to finish grilling)")
        if answer.strip().lower() in {"done", "finish", "exit", "quit"}:
            transcript.append((round_output, "Confirmed shared understanding."))
            break
        transcript.append((round_output, answer))

    specs_dir = repo_dir / "specs"
    specs_dir.mkdir(parents=True, exist_ok=True)
    notes_path = specs_dir / "GRILL_NOTES.md"
    lines = [f"# Grill Notes\n\n## Idea\n{idea}\n"]
    for idx, (q, a) in enumerate(transcript, start=1):
        lines.append(f"## Round {idx}\n\n{q}\n\n### Answers\n{a}\n")
    notes_path.write_text("\n".join(lines), encoding="utf-8")
    console.print(f"[green]Saved grill notes to:[/green] {notes_path}")


@app.command()
def spec(
    idea: str = typer.Option("", "--idea", help="Application idea to decompose into specs"),
    from_prd: Path | None = typer.Option(None, "--from-prd", help="Optional PRD markdown file"),
    repo_dir: Path = typer.Option(Path("."), "--repo-dir"),
    push_state: bool = typer.Option(False, "--push-state"),
) -> None:
    """Phase 1 (Soul): Generate CAPABILITY_MAP.yaml, SPEC-*.md, and wait for approval."""
    cfg = load_config(repo_dir / "pipeline.config.yaml")
    store = StateStore(_state_dir(repo_dir))
    gemini = GeminiClient()
    judge = create_judge_client(cfg, repo_dir=repo_dir)

    extra_context: str | None = None
    if from_prd is not None:
        if not from_prd.is_file():
            raise typer.BadParameter(f"PRD file not found: {from_prd}")
        extra_context = from_prd.read_text(encoding="utf-8")

    resolved_idea = idea.strip()
    if not resolved_idea:
        for candidate in (from_prd, repo_dir / "specs" / "PRD.md", repo_dir / "specs" / "GRILL_NOTES.md"):
            if candidate is not None and candidate.is_file():
                resolved_idea = candidate.read_text(encoding="utf-8")[:4000]
                break
    if not resolved_idea:
        raise typer.BadParameter(
            "Provide --idea or create specs/PRD.md / specs/GRILL_NOTES.md first."
        )

    cap_map, spec_paths, verdict = run_spec_phase(
        idea=resolved_idea,
        repo_dir=repo_dir,
        config=cfg,
        gemini=gemini,
        judge=judge,
        state_store=store,
        soul_context_extra=extra_context,
    )
    if (repo_dir / ".git").exists():
        sync_to_state_branch(repo_dir, store, cfg.execution.state_branch, push=push_state)
    console.print(
        f"[green]Soul phase complete:[/green] {len(spec_paths)} specs for '{cap_map.project_name}'. "
        f"Claude audit: {verdict.verdict.value} ({verdict.score}/100)."
    )


@app.command("audit-soul")
def audit_soul(
    repo_dir: Path = typer.Option(Path("."), "--repo-dir"),
    push_state: bool = typer.Option(False, "--push-state"),
) -> None:
    """Phase 1D (Soul): Run a final isolated Claude Judge pass over all Soul artifacts."""
    cfg = load_config(repo_dir / "pipeline.config.yaml")
    store = StateStore(_state_dir(repo_dir))
    judge = create_judge_client(cfg, repo_dir=repo_dir)

    verdict, soul_sha = run_soul_final_claude_audit(
        repo_dir=repo_dir,
        config=cfg,
        judge=judge,
        state_store=store,
    )
    if (repo_dir / ".git").exists():
        sync_to_state_branch(repo_dir, store, cfg.execution.state_branch, push=push_state)

    color = "green" if verdict.verdict == VerdictType.APPROVE else "red"
    console.print(
        f"[{color}]Final Claude Soul Audit:[/{color}] {verdict.verdict.value} "
        f"({verdict.score}/100) [sha={soul_sha}]"
    )
    console.print(f"Summary: {verdict.summary}")
    if verdict.blocking_issues:
        console.print("[red]Blocking issues:[/red]")
        for issue in verdict.blocking_issues:
            console.print(f"  - {issue}")
    if verdict.suggestions:
        console.print("[yellow]Suggestions:[/yellow]")
        for sug in verdict.suggestions:
            console.print(f"  - {sug}")

    if verdict.verdict != VerdictType.APPROVE:
        raise typer.Exit(code=1)


@app.command()
def approve(
    repo_dir: Path = typer.Option(Path("."), "--repo-dir"),
    push_state: bool = typer.Option(False, "--push-state"),
    run_final_claude_audit: bool = typer.Option(
        True,
        "--run-final-claude-audit/--skip-final-claude-audit",
        help="Run a final isolated Claude Judge pass before approving Soul",
    ),
) -> None:
    """Approve the Soul specification and unlock Phase 2 (Bones)."""
    cfg = load_config(repo_dir / "pipeline.config.yaml")
    store = StateStore(_state_dir(repo_dir))
    try:
        if run_final_claude_audit:
            judge = create_judge_client(cfg, repo_dir=repo_dir)
            state = approve_spec(
                store,
                repo_dir=repo_dir,
                config=cfg,
                judge=judge,
                require_claude_pass=True,
            )
        else:
            state = approve_spec(store, require_claude_pass=False)
    except RuntimeError as exc:
        if (repo_dir / ".git").exists():
            sync_to_state_branch(repo_dir, store, cfg.execution.state_branch, push=push_state)
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1)

    if (repo_dir / ".git").exists():
        sync_to_state_branch(repo_dir, store, cfg.execution.state_branch, push=push_state)
    console.print(f"[green]Spec approved[/green] for '{state.project_name}'.")


@app.command()
def bones(
    repo_dir: Path = typer.Option(Path("."), "--repo-dir"),
    push_state: bool = typer.Option(False, "--push-state"),
) -> None:
    """Phase 2 (Bones): Generate rigid PROJECT_GRAPH, dynamic TEAM_ROSTER, and Zeroshot setup."""
    cfg = load_config(repo_dir / "pipeline.config.yaml")
    store = StateStore(_state_dir(repo_dir))
    gemini = GeminiClient()
    judge = create_judge_client(cfg, repo_dir=repo_dir)
    graph, roster, verdict = run_bones_phase(
        repo_dir=repo_dir,
        config=cfg,
        gemini=gemini,
        judge=judge,
        state_store=store,
    )
    if (repo_dir / ".git").exists():
        sync_to_state_branch(repo_dir, store, cfg.execution.state_branch, push=push_state)
    console.print(
        f"[green]Bones phase complete:[/green] {len(graph.nodes)} nodes, "
        f"{len(roster.roles)} dynamic roles, Claude roster audit: {verdict.score}/100."
    )


@app.command("run-next")
def run_next(
    repo_dir: Path = typer.Option(Path("."), "--repo-dir"),
    max_minutes: int = typer.Option(25, "--max-minutes"),
    auto_rollover_local: bool = typer.Option(False, "--auto-rollover-local"),
    rollover_mode: str = typer.Option(
        "auto",
        "--rollover-mode",
        help="Rollover target: auto | antigravity_chat | local_loop | exit",
    ),
    push_state: bool = typer.Option(False, "--push-state"),
    push_code: bool = typer.Option(False, "--push-code"),
) -> None:
    """Phase 3 (Meat): Run an Elephant window with 300k/400k Drain & Rollover."""
    cfg = load_config(repo_dir / "pipeline.config.yaml")
    store = StateStore(_state_dir(repo_dir))
    gemini = GeminiClient()
    judge = create_judge_client(cfg, repo_dir=repo_dir)
    judge_prompt = load_prompt(
        repo_dir,
        "judge_code.md",
        fallback="Verify against acceptance criteria.",
    )
    verifier = ZeroshotVerifierAdapter(
        verification_cfg=cfg.verification,
        claude_judge=judge,
        judge_model=cfg.models.judge,
        judge_system_prompt=judge_prompt,
        repo_dir=repo_dir,
    )
    runner = MinnowRunner(
        repo_dir=repo_dir,
        config=cfg,
        gemini=gemini,
        verifier=verifier,
        state_store=store,
        push_to_remote=push_code,
    )
    elephant = ElephantOrchestrator(config=cfg, state_store=store, minnow_runner=runner)

    while True:
        result = asyncio.run(elephant.run_window(max_minutes=max_minutes))
        if (repo_dir / ".git").exists():
            sync_to_state_branch(repo_dir, store, cfg.execution.state_branch, push=push_state)

        gh_out = os.environ.get("GITHUB_OUTPUT")
        if gh_out:
            with open(gh_out, "a", encoding="utf-8") as fh:
                fh.write(f"window_status={result.status}\n")
                fh.write(f"window_index={result.window_index}\n")

        console.print(
            f"[cyan]Window #{result.window_index} finished with status={result.status}[/cyan]"
        )
        if result.status in {"ROLLOVER_REQUIRED", "TIME_BUDGET_REACHED"} and result.handoff is not None:
            effective_mode = rollover_mode
            if effective_mode == "auto":
                if os.environ.get("GITHUB_ACTIONS") == "true":
                    effective_mode = "exit"
                elif auto_rollover_local:
                    effective_mode = "local_loop"
                elif os.environ.get("ANTIGRAVITY_LS_ADDRESS") and os.environ.get(
                    "ANTIGRAVITY_CSRF_TOKEN"
                ):
                    effective_mode = "antigravity_chat"
                else:
                    effective_mode = "local_loop"

            if effective_mode == "antigravity_chat":
                conv_id = open_rollover_antigravity_chat(
                    handoff=result.handoff,
                    project_name=result.state.project_name,
                    repo_dir=repo_dir,
                )
                store.append_event(
                    PipelineEvent(
                        level="info",
                        window_index=result.window_index,
                        role="elephant",
                        event_type="ROLLOVER_CHAT_OPENED",
                        message=(
                            f"Opened new Antigravity chat `{conv_id}` for Window "
                            f"#{result.handoff.next_window_index}."
                        ),
                        meta={
                            "new_conversation_id": conv_id,
                            "next_window_index": result.handoff.next_window_index,
                        },
                    )
                )
                if (repo_dir / ".git").exists():
                    sync_to_state_branch(repo_dir, store, cfg.execution.state_branch, push=push_state)
                console.print(
                    f"[green]Opened fresh Antigravity rollover chat:[/green] {conv_id} "
                    f"(Window #{result.handoff.next_window_index})"
                )
                break
            if effective_mode == "local_loop":
                console.print("[yellow]Opening fresh local Elephant window from handoff...[/yellow]")
                continue
        break


@app.command()
def retry(
    node_id: str = typer.Option(..., "--node-id"),
    repo_dir: Path = typer.Option(Path("."), "--repo-dir"),
    push_state: bool = typer.Option(False, "--push-state"),
) -> None:
    """Reset a BLOCKED or CHANGES_REQUESTED node back to PENDING."""
    cfg = load_config(repo_dir / "pipeline.config.yaml")
    store = StateStore(_state_dir(repo_dir))
    state = store.load_state()
    if state is None or node_id not in state.nodes:
        raise typer.BadParameter(f"Unknown node_id: {node_id}")
    state.nodes[node_id].status = NodeStatus.PENDING
    state.nodes[node_id].error = None
    store.save_state(state)
    if (repo_dir / ".git").exists():
        sync_to_state_branch(repo_dir, store, cfg.execution.state_branch, push=push_state)
    console.print(f"[green]Node '{node_id}' reset to PENDING.[/green]")


@app.command()
def status(repo_dir: Path = typer.Option(Path("."), "--repo-dir")) -> None:
    """Display pipeline DAG, Elephant 400k window status, and dynamic roster."""
    store = StateStore(_state_dir(repo_dir))
    state = store.load_state()
    if state is None:
        console.print("[yellow]No pipeline state found yet.[/yellow]")
        return

    el = state.elephant
    console.print(
        f"[bold]{state.project_name}[/bold] | Phase: {state.phase_label} | "
        f"Elephant Window #{el.window_index} ({el.phase.value}) | "
        f"Context: {el.session_context_tokens:,}/{el.hard_cap_tokens:,}"
    )
    table = Table(title="Rigid Project Graph Nodes")
    table.add_column("Node ID")
    table.add_column("Layer")
    table.add_column("Role")
    table.add_column("Status")
    table.add_column("Score")
    for n in state.graph.nodes:
        rt = state.nodes.get(n.id)
        table.add_row(
            n.id,
            n.layer.value,
            (rt.worker_instance or n.assigned_role or "-"),
            rt.status.value if rt else "-",
            str(rt.last_score) if (rt and rt.last_score is not None) else "-",
        )
    console.print(table)


@app.command("sync-state")
def sync_state(
    repo_dir: Path = typer.Option(Path("."), "--repo-dir"),
    push: bool = typer.Option(False, "--push"),
) -> None:
    """Sync local .pipeline-state/ into orphan pipeline-state git branch."""
    cfg = load_config(repo_dir / "pipeline.config.yaml")
    store = StateStore(_state_dir(repo_dir))
    changed = sync_to_state_branch(repo_dir, store, cfg.execution.state_branch, push=push)
    console.print(json.dumps({"synced": True, "committed": changed, "pushed": push}))


@app.command("check-context")
def check_context(
    repo_dir: Path = typer.Option(Path("."), "--repo-dir"),
    transcript: Path | None = typer.Option(None, "--transcript"),
    conversation_id: str | None = typer.Option(None, "--conversation-id"),
    tokens: int | None = typer.Option(None, "--tokens"),
    json_output: bool = typer.Option(False, "--json"),
    push_state: bool = typer.Option(False, "--push-state"),
) -> None:
    """Sync real Antigravity chat tokens into state.json and check 300k/400k Drain status."""
    cfg = load_config(repo_dir / "pipeline.config.yaml")
    store = StateStore(_state_dir(repo_dir))
    state = store.load_state()
    if state is None:
        raise typer.BadParameter(f"Pipeline state not found in {_state_dir(repo_dir)}")

    measured_tokens = (
        tokens
        if tokens is not None
        else read_antigravity_transcript_tokens(transcript_path=transcript, conversation_id=conversation_id)
    )
    soft_drain = cfg.orchestrator_context.soft_drain_tokens
    hard_cap = cfg.orchestrator_context.hard_cap_tokens

    handoff = store.load_handoff()
    if (
        handoff is not None
        and state.elephant.phase == OrchestratorPhase.ROLLOVER
        and measured_tokens < soft_drain
    ):
        state.elephant.window_index = handoff.next_window_index
        state.elephant.phase = OrchestratorPhase.DISPATCHING
        store.clear_handoff()
        store.append_event(
            PipelineEvent(
                level="info",
                window_index=state.elephant.window_index,
                role="elephant",
                event_type="WINDOW_RESUMED",
                message=(
                    f"Opened fresh Elephant window #{state.elephant.window_index} "
                    f"from handoff: {handoff.compact_summary}"
                ),
            )
        )

    state.elephant.session_context_tokens = measured_tokens
    state.elephant.soft_drain_tokens = soft_drain
    state.elephant.hard_cap_tokens = hard_cap

    if (
        measured_tokens >= soft_drain
        and state.elephant.phase != OrchestratorPhase.DRAINING
        and state.phase_label in {"bones", "meat"}
    ):
        state.elephant.phase = OrchestratorPhase.DRAINING
        store.append_event(
            PipelineEvent(
                level="warn",
                window_index=state.elephant.window_index,
                role="elephant",
                event_type="CONTEXT_DRAIN_STARTED",
                message=(
                    f"Soft drain threshold reached ({measured_tokens}/{soft_drain} tokens). "
                    "Halting new dispatches and awaiting in-flight work before rollover."
                ),
                meta={
                    "session_context_tokens": measured_tokens,
                    "soft_drain_tokens": soft_drain,
                    "next_window_index": state.elephant.window_index + 1,
                },
            )
        )

    store.save_state(state)
    if (repo_dir / ".git").exists():
        sync_to_state_branch(repo_dir, store, cfg.execution.state_branch, push=push_state)

    pending_nodes = [
        nid
        for nid, rt in state.nodes.items()
        if rt.status in {NodeStatus.PENDING, NodeStatus.IN_PROGRESS, NodeStatus.CHANGES_REQUESTED}
    ]
    blocked_nodes = [
        nid for nid, rt in state.nodes.items() if rt.status == NodeStatus.BLOCKED
    ]
    should_drain = measured_tokens >= soft_drain or state.elephant.phase == OrchestratorPhase.DRAINING
    can_dispatch = (not should_drain) and state.elephant.phase in {
        OrchestratorPhase.IDLE,
        OrchestratorPhase.DISPATCHING,
    }

    summary = {
        "window_index": state.elephant.window_index,
        "phase": state.elephant.phase.value,
        "session_context_tokens": measured_tokens,
        "soft_drain_tokens": soft_drain,
        "hard_cap_tokens": hard_cap,
        "can_dispatch": can_dispatch,
        "should_drain": should_drain,
        "pending_nodes": pending_nodes,
        "blocked_nodes": blocked_nodes,
    }
    if json_output:
        typer.echo(json.dumps(summary, ensure_ascii=False))
    else:
        console.print(
            f"[bold]{state.project_name}[/bold] | Window #{summary['window_index']} ({summary['phase']}) | "
            f"Context: {measured_tokens:,}/{soft_drain:,} (hard cap {hard_cap:,}) | "
            f"can_dispatch={can_dispatch} | pending={len(pending_nodes)} | blocked={len(blocked_nodes)}"
        )


@app.command("rollover")
def rollover(
    repo_dir: Path = typer.Option(Path("."), "--repo-dir"),
    reason: str = typer.Option("context_rollover_300k", "--reason"),
    execution_mode: str = typer.Option("antigravity_native", "--execution-mode"),
    project_id: str | None = typer.Option(None, "--project-id"),
    model: str = typer.Option("pro", "--model"),
    tokens: int | None = typer.Option(None, "--tokens"),
    transcript: Path | None = typer.Option(None, "--transcript"),
    extra_notes: str = typer.Option("", "--extra-notes"),
    title: str | None = typer.Option(None, "--title"),
    dry_run: bool = typer.Option(False, "--dry-run"),
    push_state: bool = typer.Option(False, "--push-state"),
) -> None:
    """Save compact handoff.json and open a fresh Elephant Antigravity chat for the next window."""
    cfg = load_config(repo_dir / "pipeline.config.yaml")
    store = StateStore(_state_dir(repo_dir))
    state = store.load_state()
    if state is None:
        raise typer.BadParameter(f"Pipeline state not found in {_state_dir(repo_dir)}")

    measured_tokens = tokens
    if measured_tokens is None:
        measured_tokens = read_antigravity_transcript_tokens(transcript_path=transcript)
    if measured_tokens <= 0:
        measured_tokens = state.elephant.session_context_tokens

    guard = ContextWindowGuard(
        window_index=state.elephant.window_index,
        soft_drain_tokens=cfg.orchestrator_context.soft_drain_tokens,
        hard_cap_tokens=cfg.orchestrator_context.hard_cap_tokens,
        max_parallel_workers=cfg.team_limits.max_parallel_workers,
        max_receipt_chars=cfg.orchestrator_context.max_receipt_chars,
        initial_tokens=measured_tokens,
        rollover_history=state.elephant.rollover_history,
    )
    snap = guard.build_handoff(state, reason=reason)
    handoff_path = store.save_handoff(snap)
    state.elephant = guard.to_elephant_state()
    store.save_state(state)
    store.append_event(
        PipelineEvent(
            level="warn",
            window_index=snap.window_index,
            role="elephant",
            event_type="CONTEXT_ROLLOVER",
            message=snap.compact_summary,
        )
    )

    conv_id: str | None = None
    if not dry_run:
        conv_id = open_rollover_antigravity_chat(
            handoff=snap,
            project_name=state.project_name,
            repo_dir=repo_dir,
            project_id=project_id,
            model=model,
            execution_mode=execution_mode,
            extra_notes=extra_notes,
            title=title,
        )
        store.append_event(
            PipelineEvent(
                level="info",
                window_index=snap.window_index,
                role="elephant",
                event_type="ROLLOVER_CHAT_OPENED",
                message=(
                    f"Opened new Antigravity chat `{conv_id}` for Window #{snap.next_window_index}."
                ),
                meta={
                    "from_conversation_id": os.environ.get("ANTIGRAVITY_CONVERSATION_ID", ""),
                    "new_conversation_id": conv_id,
                    "next_window_index": snap.next_window_index,
                },
            )
        )

    if (repo_dir / ".git").exists():
        sync_to_state_branch(repo_dir, store, cfg.execution.state_branch, push=push_state)

    typer.echo(
        json.dumps(
            {
                "window_index": snap.window_index,
                "next_window_index": snap.next_window_index,
                "conversation_id": conv_id,
                "handoff_file": handoff_path.as_posix(),
            },
            ensure_ascii=False,
        )
    )


def _inject_gradle_rerun(cmd: str) -> str:
    if ":app:ktlintCheck" in cmd and "--rerun" not in cmd:
        cmd = cmd.replace(":app:ktlintCheck", ":app:ktlintCheck --rerun")
    if ":app:testDebugUnitTest" in cmd:
        parts = cmd.split("--tests")
        if "--rerun" not in parts[0]:
            cmd = cmd.replace(":app:testDebugUnitTest", ":app:testDebugUnitTest --rerun")
    return cmd


def _collect_gradle_xml_summary(repo_dir: Path, package_prefix: str = "") -> str:
    results_dir = repo_dir / "android" / "app" / "build" / "test-results" / "testDebugUnitTest"
    if not results_dir.is_dir():
        return ""
    pattern = f"TEST-{package_prefix}*.xml" if package_prefix else "TEST-*.xml"
    lines: list[str] = []
    for xml_file in sorted(results_dir.glob(pattern)):
        try:
            root = ET.fromstring(xml_file.read_text(encoding="utf-8", errors="replace"))
        except ET.ParseError:
            continue
        name = root.attrib.get("name", xml_file.stem)
        tests = root.attrib.get("tests", "?")
        skipped = root.attrib.get("skipped", "?")
        failures = root.attrib.get("failures", "?")
        errors = root.attrib.get("errors", "?")
        cases = [
            f"{tc.attrib.get('name')}({'FAIL' if len(tc) else 'PASS'})"
            for tc in root.findall("testcase")
        ]
        lines.append(
            f"{name}: tests={tests}, skipped={skipped}, failures={failures}, errors={errors} -> [{', '.join(cases)}]"
        )
    return "\n".join(lines)


def _run_verify_shell(cmd: str, cwd: Path) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    adapted = _inject_gradle_rerun(cmd)
    if os.name == "nt":
        sdk_default = Path(env.get("LOCALAPPDATA", "")) / "Android" / "Sdk"
        if "ANDROID_HOME" not in env and sdk_default.is_dir():
            env["ANDROID_HOME"] = str(sdk_default)
        adapted = adapted.replace("'./gradlew'", "'gradlew.bat'").replace("./gradlew", "gradlew.bat")
    return subprocess.run(
        adapted,
        cwd=str(cwd),
        shell=True,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=600,
    )


@app.command("verify-node")
def verify_node(
    repo_dir: Path = typer.Option(Path("."), "--repo-dir"),
    node_id: str = typer.Option(..., "--node-id"),
    attempt: int = typer.Option(1, "--attempt"),
    extra_evidence: str = typer.Option("", "--extra-evidence"),
    commit_on_approve: bool = typer.Option(False, "--commit-on-approve"),
    push: bool = typer.Option(False, "--push"),
    skip_ac_checks: bool = typer.Option(False, "--skip-ac-checks"),
) -> None:
    """Run verify_cmd, AC-* checks, and strictly isolated Judge verification for one DAG node."""
    resolved_repo = repo_dir.resolve()
    cfg = load_config(resolved_repo / "pipeline.config.yaml")
    store = StateStore(_state_dir(resolved_repo))
    state = store.load_state()
    if state is None:
        raise typer.BadParameter(f"Pipeline state not found in {_state_dir(resolved_repo)}")

    node = next((n for n in state.graph.nodes if n.id == node_id), None)
    if node is None:
        raise typer.BadParameter(f"Unknown node_id: {node_id}")

    py_paths = [p for p in node.artifact_paths if p.endswith(".py")]
    extra_lint = ""
    if py_paths and "ruff check" not in node.verify_cmd:
        lint_cmd = "ruff check " + " ".join(f'"{p}"' for p in py_paths)
        lint_res = _run_verify_shell(lint_cmd, resolved_repo)
        extra_lint = (
            f"\n--- Lint Check: {lint_cmd} (rc={lint_res.returncode}) ---\n"
            f"{lint_res.stdout.strip()}\n{lint_res.stderr.strip()}"
        )
        if lint_res.returncode != 0:
            console.print(f"[red]ruff check failed:[/red]\n{extra_lint}")
            raise typer.Exit(code=1)

    verify_res = _run_verify_shell(node.verify_cmd, resolved_repo)
    xml_summary = (
        _collect_gradle_xml_summary(resolved_repo)
        if ":app:testDebugUnitTest" in node.verify_cmd
        else ""
    )
    qa_parts = [
        f"Command: {node.verify_cmd}",
        f"Return code: {verify_res.returncode}",
        f"Gradle XML Summary:\n{xml_summary}" if xml_summary else "",
        extra_lint,
        f"STDOUT:\n{verify_res.stdout}",
        f"STDERR:\n{verify_res.stderr}",
    ]
    if not skip_ac_checks:
        for ac in node.acceptance_criteria:
            if ac.manual or not ac.check.strip():
                continue
            ac_res = _run_verify_shell(ac.check, resolved_repo)
            qa_parts.append(
                f"\n--- {ac.id}: {ac.check} (rc={ac_res.returncode}) ---\n"
                f"{ac_res.stdout.strip()}\n{ac_res.stderr.strip()}"
            )
    if extra_evidence.strip():
        qa_parts.insert(3, f"\n--- Extra Evidence ---\n{extra_evidence.strip()}")
    qa_report = "\n".join(part for part in qa_parts if part)

    if verify_res.returncode != 0:
        console.print(f"[red]verify_cmd failed with rc={verify_res.returncode}:[/red]\n{qa_report}")
        raise typer.Exit(code=1)

    diff_stat = _run_verify_shell("git diff --cached --stat", resolved_repo).stdout
    git_diff = _run_verify_shell("git diff --cached", resolved_repo).stdout
    names_raw = _run_verify_shell("git diff --cached --name-only", resolved_repo).stdout
    changed_files = [ln.strip() for ln in names_raw.splitlines() if ln.strip()]
    if len(git_diff) > 25000:
        test_files = [f for f in changed_files if "test" in f.lower()]
        test_diff = ""
        if test_files:
            quoted = " ".join(f'"{f}"' for f in test_files)
            test_diff = _run_verify_shell(f"git diff --cached -- {quoted}", resolved_repo).stdout
        git_diff = (
            f"# Diff Stat:\n{diff_stat}\n\n"
            f"# Test File Diffs (prioritized):\n{test_diff}\n\n"
            f"# Full Staged Diff:\n{git_diff}"
        )

    spec_path = resolved_repo / "specs" / f"SPEC-{node.module_id}.md"
    spec_md = spec_path.read_text(encoding="utf-8") if spec_path.is_file() else ""
    plan_path = resolved_repo / ".zeroshot" / "plans" / f"{node.id}.md"
    plan_md = plan_path.read_text(encoding="utf-8") if plan_path.is_file() else ""
    judge_prompt = load_prompt(
        resolved_repo, "judge_code.md", fallback="Verify against acceptance criteria."
    )

    rt = state.nodes[node.id]
    worker_instance = f"{node.assigned_role or 'worker'}#1"
    if rt.status == NodeStatus.PENDING:
        rt.status = NodeStatus.IN_PROGRESS
        rt.active_role = node.assigned_role
        rt.worker_instance = worker_instance
        rt.started_at = rt.started_at or utc_now_iso()
        rt.updated_at = utc_now_iso()
        store.append_event(
            PipelineEvent(
                level="info",
                window_index=state.elephant.window_index,
                node_id=node.id,
                role=worker_instance,
                event_type="MINNOW_DISPATCHED",
                message=f"Dispatched `{node.id}` to `{worker_instance}`.",
            )
        )
        store.save_state(state)

    judge = create_judge_client(cfg, repo_dir=resolved_repo)
    verdict, usage = judge.judge_node(
        model=cfg.models.judge,
        node=node,
        spec_md=spec_md,
        zeroshot_plan_md=plan_md,
        git_diff=git_diff,
        qa_report=qa_report,
        changed_files=changed_files or node.artifact_paths,
        attempt=attempt,
        system_prompt=judge_prompt,
    )
    store.save_review(node.id, attempt, verdict)
    console.print(json.dumps(verdict.model_dump(mode="json"), indent=2, ensure_ascii=False))

    state.token_usage["claude"].input_tokens += usage.input_tokens
    state.token_usage["claude"].output_tokens += usage.output_tokens

    approved = (
        verdict.verdict == VerdictType.APPROVE
        and verdict.score >= cfg.verification.min_approve_score
    )
    if approved:
        rt.status = NodeStatus.DONE
        rt.branch = cfg.base_branch
        done_count = sum(1 for item in state.nodes.values() if item.status == NodeStatus.DONE)
        rt.tag = f"iter-{done_count:03d}-{node.id}"
        rt.attempt = attempt
        rt.last_verdict = verdict.verdict
        rt.last_score = verdict.score
        rt.error = None
        rt.updated_at = utc_now_iso()
        store.append_event(
            PipelineEvent(
                level="success",
                window_index=state.elephant.window_index,
                node_id=node.id,
                role=worker_instance,
                event_type="MINNOW_FINISHED",
                message=f"`{node.id}` -> DONE (Judge: {verdict.score}/100 via {verdict.verifier_engine})",
            )
        )
        if all(item.status == NodeStatus.DONE for item in state.nodes.values()):
            state.phase_label = "completed"
        store.save_state(state)

        if commit_on_approve:
            commit_msg = f"feat({node.module_id}): {node.title} [judge:{verdict.score}/100]"
            c_res = subprocess.run(
                ["git", "commit", "-m", commit_msg],
                cwd=str(resolved_repo),
                capture_output=True,
                text=True,
                encoding="utf-8",
            )
            if c_res.returncode != 0:
                console.print(f"[red]git commit failed:[/red] {c_res.stderr}")
                raise typer.Exit(code=1)
            subprocess.run(["git", "tag", "-f", rt.tag], cwd=str(resolved_repo), check=True)
            if push:
                subprocess.run(
                    ["git", "push", "origin", cfg.base_branch],
                    cwd=str(resolved_repo),
                    check=True,
                )
                subprocess.run(
                    ["git", "push", "origin", rt.tag, "--force"],
                    cwd=str(resolved_repo),
                    check=True,
                )
        if (resolved_repo / ".git").exists():
            sync_to_state_branch(resolved_repo, store, cfg.execution.state_branch, push=push)
        return

    if verdict.verdict == VerdictType.ESCALATE:
        rt.status = NodeStatus.BLOCKED
        rt.attempt = attempt
        rt.last_verdict = verdict.verdict
        rt.last_score = verdict.score
        rt.error = "; ".join(verdict.blocking_issues or [verdict.summary])
        rt.updated_at = utc_now_iso()
        store.save_state(state)
        if (resolved_repo / ".git").exists():
            sync_to_state_branch(resolved_repo, store, cfg.execution.state_branch, push=push)
        console.print(f"[red][HUMAN_BLOCKER] Judge escalated `{node.id}`:[/red] {rt.error}")
        raise typer.Exit(code=3)

    rt.status = NodeStatus.CHANGES_REQUESTED
    rt.attempt = attempt
    rt.last_verdict = verdict.verdict
    rt.last_score = verdict.score
    rt.error = "; ".join(verdict.blocking_issues or [verdict.summary])
    rt.updated_at = utc_now_iso()
    store.save_state(state)
    if (resolved_repo / ".git").exists():
        sync_to_state_branch(resolved_repo, store, cfg.execution.state_branch, push=push)
    raise typer.Exit(code=2)


if __name__ == "__main__":
    app()
