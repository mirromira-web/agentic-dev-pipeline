"""Typer CLI entrypoint for the Autonomous Spec-Driven Agentic Dev Pipeline."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path

import typer
from rich.console import Console
from rich.table import Table

from orchestrator.agents.bones_pipeline import run_bones_phase
from orchestrator.agents.elephant import ElephantOrchestrator, open_rollover_antigravity_chat
from orchestrator.agents.minnow import MinnowRunner
from orchestrator.agents.spec_pipeline import (
    approve_spec,
    run_grill_round,
    run_soul_final_claude_audit,
    run_spec_phase,
)
from orchestrator.config import load_config
from orchestrator.llm.claude_judge import create_judge_client
from orchestrator.llm.gemini_client import GeminiClient
from orchestrator.llm.zeroshot_adapter import ZeroshotVerifierAdapter
from orchestrator.models import NodeStatus, PipelineEvent, VerdictType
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


if __name__ == "__main__":
    app()
