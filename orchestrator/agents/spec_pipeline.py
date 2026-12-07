"""Phase 1 (Soul / Душа): Capability Map, Module Specifications, and Claude Spec Audit."""

from __future__ import annotations

import hashlib
from pathlib import Path

import yaml

from orchestrator.config import PipelineConfig
from orchestrator.dag import validate_dag, validate_spec_markdown
from orchestrator.llm.claude_judge import ClaudeJudgeProtocol
from orchestrator.llm.gemini_client import GeminiClientProtocol, TokenUsage
from orchestrator.llm.zeroshot_adapter import render_zeroshot_plan
from orchestrator.models import (
    CapabilityMap,
    GraphLayer,
    GraphNode,
    JudgeVerdict,
    NodeRuntimeState,
    NodeStatus,
    OrchestratorPhase,
    PipelineEvent,
    PipelineState,
    ProjectGraph,
    VerdictType,
)
from orchestrator.prompt_loader import load_prompt
from orchestrator.state_store import StateStore


def _load_prompt(repo_dir: Path, name: str) -> str:
    return load_prompt(repo_dir, name)


def compute_soul_sha(repo_dir: Path | str) -> str:
    """Compute a deterministic 16-char SHA-256 digest over all Soul phase artifacts."""
    root = Path(repo_dir)
    paths: list[Path] = []
    specs_dir = root / "specs"
    if specs_dir.is_dir():
        cap = specs_dir / "CAPABILITY_MAP.yaml"
        if cap.is_file():
            paths.append(cap)
        paths.extend(sorted(specs_dir.glob("SPEC-*.md")))
        for extra in ("GRILL_NOTES.md", "PRD.md"):
            p = specs_dir / extra
            if p.is_file():
                paths.append(p)
    for root_doc in ("GLOSSARY.md", "GLOSSARY-MAP.md"):
        p = root / root_doc
        if p.is_file():
            paths.append(p)
    adr_dir = root / "docs" / "adr"
    if adr_dir.is_dir():
        paths.extend(sorted(adr_dir.glob("*.md")))

    h = hashlib.sha256()
    for p in sorted(set(paths), key=lambda x: x.relative_to(root).as_posix()):
        rel = p.relative_to(root).as_posix()
        h.update(rel.encode("utf-8"))
        h.update(b"\x00")
        h.update(p.read_bytes())
        h.update(b"\x00")
    return h.hexdigest()[:16]


def _apply_min_score_gate(verdict: JudgeVerdict, min_approve_score: int) -> JudgeVerdict:
    """Downgrade APPROVE to CHANGES_REQUESTED if score falls below min_approve_score."""
    if verdict.verdict == VerdictType.APPROVE and verdict.score < min_approve_score:
        return verdict.model_copy(
            update={
                "verdict": VerdictType.CHANGES_REQUESTED,
                "blocking_issues": list(verdict.blocking_issues)
                + [
                    f"Score {verdict.score} is below min_approve_score={min_approve_score}."
                ],
            }
        )
    return verdict


def _build_soul_nodes(cap_map: CapabilityMap) -> list[GraphNode]:
    return [
        GraphNode(
            id=f"spec-{mod.module_id}",
            title=f"Spec: {mod.title}",
            layer=GraphLayer.SOUL,
            module_id=mod.module_id,
            description=mod.responsibility,
            depends_on=[f"spec-{d}" for d in mod.depends_on],
            assigned_role="spec_writer",
            artifact_paths=[f"specs/SPEC-{mod.module_id}.md"],
            verify_cmd=mod.verify_cmd,
        )
        for mod in cap_map.modules
    ]


def collect_soul_context(repo_dir: Path | str) -> dict[str, str]:
    """Collect optional Matt Pocock Soul docs (GLOSSARY, ADRs, GRILL_NOTES, PRD) if present."""
    root = Path(repo_dir)
    docs: dict[str, str] = {}
    candidates = [
        root / "GLOSSARY.md",
        root / "GLOSSARY-MAP.md",
        root / "specs" / "GRILL_NOTES.md",
        root / "specs" / "PRD.md",
    ]
    adr_dir = root / "docs" / "adr"
    if adr_dir.is_dir():
        candidates.extend(sorted(adr_dir.glob("*.md")))

    for path in candidates:
        if path.is_file():
            content = path.read_text(encoding="utf-8").strip()
            if content:
                rel = path.relative_to(root).as_posix()
                docs[rel] = content
    return docs


def format_soul_context(soul_ctx: dict[str, str], max_chars: int = 24000) -> str:
    """Format collected Soul docs into a bounded prompt context block."""
    if not soul_ctx:
        return ""
    sections = [
        f"### {rel_path}\n{content}"
        for rel_path, content in soul_ctx.items()
    ]
    combined = "\n\n".join(sections)
    if len(combined) > max_chars:
        return combined[:max_chars] + "\n\n[truncated]"
    return combined


def run_grill_round(
    *,
    idea: str,
    transcript: list[tuple[str, str]],
    repo_dir: Path | str,
    config: PipelineConfig,
    gemini: GeminiClientProtocol,
) -> tuple[str, TokenUsage]:
    """Run one Matt Pocock design-tree frontier grilling round."""
    root = Path(repo_dir)
    griller_prompt = _load_prompt(root, "griller.md")
    soul_text = format_soul_context(collect_soul_context(root), max_chars=12000)

    parts = [f"Application Idea:\n{idea}"]
    if soul_text:
        parts.append(f"Existing Domain Context:\n{soul_text}")
    if transcript:
        history_lines = []
        for idx, (questions, answers) in enumerate(transcript, start=1):
            history_lines.append(f"--- Round {idx} Questions ---\n{questions}")
            history_lines.append(f"--- Round {idx} User Answers ---\n{answers}")
        parts.append("Prior Interview Rounds:\n" + "\n\n".join(history_lines))
        parts.append(
            "Recompute the design-tree frontier from the user's latest answers. "
            "Ask the next frontier round, or state that the frontier is empty and produce the Settled Decisions Summary."
        )
    else:
        parts.append(
            "Start Round 1: map the design tree and ask only the initial frontier questions "
            "whose prerequisites are already settled."
        )

    return gemini.generate_text(
        model=config.models.architect,
        system_prompt=griller_prompt,
        user_prompt="\n\n".join(parts),
    )


def run_spec_phase(
    *,
    idea: str,
    repo_dir: Path | str,
    config: PipelineConfig,
    gemini: GeminiClientProtocol,
    judge: ClaudeJudgeProtocol,
    state_store: StateStore,
    soul_context_extra: str | None = None,
) -> tuple[CapabilityMap, dict[str, Path], JudgeVerdict]:
    """Generate CAPABILITY_MAP.yaml, SPEC-<module>.md files, audit via Claude, and wait for approval."""
    root = Path(repo_dir)
    specs_dir = root / "specs"
    specs_dir.mkdir(parents=True, exist_ok=True)

    soul_ctx = collect_soul_context(root)
    soul_context_text = format_soul_context(soul_ctx)
    if soul_context_extra and soul_context_extra.strip():
        extra_block = f"### Additional Soul Context\n{soul_context_extra.strip()}"
        soul_context_text = (
            f"{soul_context_text}\n\n{extra_block}" if soul_context_text else extra_block
        )

    # 1. Architect generates CAPABILITY_MAP
    arch_prompt = _load_prompt(root, "architect.md")
    arch_user_prompt = f"Application Idea:\n{idea}\n\n"
    if soul_context_text:
        arch_user_prompt += f"Domain & Grilling Context:\n{soul_context_text}\n\n"
    arch_user_prompt += "Produce the CapabilityMap."
    cap_map, arch_usage = gemini.generate_structured(
        model=config.models.architect,
        system_prompt=arch_prompt,
        user_prompt=arch_user_prompt,
        schema=CapabilityMap,
    )
    cap_yaml = yaml.safe_dump(cap_map.model_dump(mode="json"), sort_keys=False, allow_unicode=True)
    cap_path = specs_dir / "CAPABILITY_MAP.yaml"
    cap_path.write_text(cap_yaml, encoding="utf-8")

    # 2. Spec Writer writes SPEC-<module_id>.md for each module
    spec_prompt = _load_prompt(root, "spec_writer.md")
    spec_paths: dict[str, Path] = {}
    specs_by_module: dict[str, str] = {}
    spec_in_tokens = arch_usage.input_tokens
    spec_out_tokens = arch_usage.output_tokens

    for mod in cap_map.modules:
        mod_prompt = (
            f"Project: {cap_map.project_name}\n"
            f"Overall Objective: {cap_map.objective}\n"
            f"Tech Stack: {', '.join(cap_map.tech_stack)}\n"
            f"Module: {mod.module_id} — {mod.title}\n"
            f"Responsibility: {mod.responsibility}\n"
            f"Depends on: {mod.depends_on}\n"
            f"Contracts: {mod.contracts}\n"
            f"Default verify command: {mod.verify_cmd}\n\n"
        )
        if soul_context_text:
            mod_prompt += f"Domain & Grilling Context:\n{soul_context_text[:12000]}\n\n"
        mod_prompt += "Write the full Markdown spec with all 7 required headings."
        spec_md, u = gemini.generate_text(
            model=config.models.spec_writer,
            system_prompt=spec_prompt,
            user_prompt=mod_prompt,
        )
        spec_in_tokens += u.input_tokens
        spec_out_tokens += u.output_tokens

        missing = validate_spec_markdown(spec_md)
        if missing:
            fix_md, u_fix = gemini.generate_text(
                model=config.models.spec_writer,
                system_prompt=spec_prompt,
                user_prompt=(
                    f"The previous draft for `{mod.module_id}` missed required sections: {missing}.\n"
                    f"Rewrite the complete spec preserving all content and adding those headings:\n\n{spec_md}"
                ),
            )
            spec_in_tokens += u_fix.input_tokens
            spec_out_tokens += u_fix.output_tokens
            if not validate_spec_markdown(fix_md):
                spec_md = fix_md

        spec_file = specs_dir / f"SPEC-{mod.module_id}.md"
        spec_file.write_text(spec_md, encoding="utf-8")
        spec_paths[mod.module_id] = spec_file
        specs_by_module[mod.module_id] = spec_md

    # 3. Claude Judge audits specs before human approval gate
    judge_prompt = _load_prompt(root, "judge_spec.md")
    audit_kwargs: dict[str, object] = {
        "model": config.models.judge,
        "capability_map_yaml": cap_yaml,
        "specs_by_module": specs_by_module,
        "system_prompt": judge_prompt,
    }
    if soul_context_text:
        audit_kwargs["soul_context"] = soul_context_text
    audit_verdict, judge_usage = judge.audit_specification(**audit_kwargs)  # type: ignore[arg-type]
    audit_verdict = _apply_min_score_gate(audit_verdict, config.verification.min_approve_score)
    state_store.save_review("spec-soul-audit", 1, audit_verdict)
    soul_sha = compute_soul_sha(root)

    # 4. Initialize PipelineState at AWAITING_APPROVAL
    soul_nodes = _build_soul_nodes(cap_map)
    graph = ProjectGraph(project_name=cap_map.project_name, nodes=soul_nodes)
    zs_plans_dir = root / ".zeroshot" / "plans"
    zs_plans_dir.mkdir(parents=True, exist_ok=True)
    for snode in soul_nodes:
        (zs_plans_dir / f"{snode.id}.md").write_text(
            render_zeroshot_plan(snode), encoding="utf-8"
        )
    node_states = {
        n.id: NodeRuntimeState(
            node_id=n.id,
            status=(
                NodeStatus.AWAITING_APPROVAL
                if audit_verdict.verdict == VerdictType.APPROVE
                else NodeStatus.CHANGES_REQUESTED
            ),
            active_role="spec_writer",
            last_verdict=audit_verdict.verdict,
            last_score=audit_verdict.score,
        )
        for n in soul_nodes
    }

    state = PipelineState(
        project_name=cap_map.project_name,
        phase_label="soul",
        spec_approved=False,
        bones_ready=False,
        last_soul_audit_sha=soul_sha,
        last_soul_audit_verdict=audit_verdict.verdict,
        last_soul_audit_score=audit_verdict.score,
        graph=graph,
        nodes=node_states,
    )
    state.elephant.phase = OrchestratorPhase.AWAITING_APPROVAL
    state.elephant.soft_drain_tokens = config.orchestrator_context.soft_drain_tokens
    state.elephant.hard_cap_tokens = config.orchestrator_context.hard_cap_tokens
    state.token_usage["gemini"].input_tokens += spec_in_tokens
    state.token_usage["gemini"].output_tokens += spec_out_tokens
    state.token_usage["claude"].input_tokens += judge_usage.input_tokens
    state.token_usage["claude"].output_tokens += judge_usage.output_tokens

    state_store.save_state(state)
    state_store.append_event(
        PipelineEvent(
            level="info",
            window_index=1,
            role="architect",
            event_type="SOUL_SPEC_READY",
            message=(
                f"Generated CAPABILITY_MAP + {len(cap_map.modules)} module specs. "
                f"Claude audit: {audit_verdict.verdict.value} ({audit_verdict.score}/100). "
                "Waiting for human spec approval."
            ),
            meta={
                "soul_context_files": sorted(soul_ctx.keys()),
                "soul_sha": soul_sha,
            },
        )
    )
    return cap_map, spec_paths, audit_verdict


def run_soul_final_claude_audit(
    *,
    repo_dir: Path | str,
    config: PipelineConfig,
    judge: ClaudeJudgeProtocol,
    state_store: StateStore,
) -> tuple[JudgeVerdict, str]:
    """Run an isolated final Claude Judge audit across all on-disk Soul artifacts before approval."""
    root = Path(repo_dir)
    specs_dir = root / "specs"
    cap_path = specs_dir / "CAPABILITY_MAP.yaml"
    if not cap_path.is_file():
        raise FileNotFoundError(f"Missing CAPABILITY_MAP.yaml at {cap_path}")

    cap_yaml = cap_path.read_text(encoding="utf-8")
    cap_map = CapabilityMap.model_validate(yaml.safe_load(cap_yaml))
    soul_nodes = _build_soul_nodes(cap_map)
    graph = ProjectGraph(project_name=cap_map.project_name, nodes=soul_nodes)
    validate_dag(graph)

    specs_by_module: dict[str, str] = {}
    structural_issues: list[str] = []
    for mod in cap_map.modules:
        spec_file = specs_dir / f"SPEC-{mod.module_id}.md"
        if not spec_file.is_file():
            specs_by_module[mod.module_id] = f"MISSING SPEC FILE: specs/SPEC-{mod.module_id}.md"
            structural_issues.append(f"Missing spec file: specs/SPEC-{mod.module_id}.md")
            continue
        content = spec_file.read_text(encoding="utf-8")
        specs_by_module[mod.module_id] = content
        missing_sections = validate_spec_markdown(content)
        if missing_sections:
            structural_issues.append(
                f"SPEC-{mod.module_id}.md is missing mandatory sections: {', '.join(missing_sections)}"
            )

    soul_ctx = collect_soul_context(root)
    formatted_ctx = format_soul_context(soul_ctx)
    notice_lines = [
        "### Final Pre-Approval Gate Notice",
        "This is the FINAL isolated Claude Judge pass before human sign-off and unlocking Phase 2 (Bones).",
    ]
    if structural_issues:
        notice_lines.append("Detected local structural issues:")
        notice_lines.extend(f"- {issue}" for issue in structural_issues)
    notice = "\n".join(notice_lines)
    audit_context = f"{notice}\n\n{formatted_ctx}".strip() if formatted_ctx else notice

    judge_prompt = _load_prompt(root, "judge_spec.md")
    verdict, judge_usage = judge.audit_specification(
        model=config.models.judge,
        capability_map_yaml=cap_yaml,
        specs_by_module=specs_by_module,
        system_prompt=judge_prompt,
        soul_context=audit_context,
    )
    verdict = _apply_min_score_gate(verdict, config.verification.min_approve_score)
    if structural_issues and verdict.verdict == VerdictType.APPROVE:
        verdict = verdict.model_copy(
            update={
                "verdict": VerdictType.CHANGES_REQUESTED,
                "blocking_issues": list(verdict.blocking_issues) + structural_issues,
            }
        )

    attempt = len(state_store.list_reviews("spec-soul-audit")) + 1
    verdict = verdict.model_copy(update={"attempt": attempt})
    state_store.save_review("spec-soul-audit", attempt, verdict)
    soul_sha = compute_soul_sha(root)

    zs_plans_dir = root / ".zeroshot" / "plans"
    zs_plans_dir.mkdir(parents=True, exist_ok=True)
    for snode in soul_nodes:
        plan_path = zs_plans_dir / f"{snode.id}.md"
        if not plan_path.exists():
            plan_path.write_text(render_zeroshot_plan(snode), encoding="utf-8")

    state = state_store.load_state()
    if state is None:
        state = PipelineState(
            project_name=cap_map.project_name,
            phase_label="soul",
            spec_approved=False,
            bones_ready=False,
            graph=graph,
            nodes={},
        )
        state.elephant.phase = OrchestratorPhase.AWAITING_APPROVAL
        state.elephant.soft_drain_tokens = config.orchestrator_context.soft_drain_tokens
        state.elephant.hard_cap_tokens = config.orchestrator_context.hard_cap_tokens
    elif not state.graph.nodes:
        state.graph = graph

    target_status = (
        NodeStatus.AWAITING_APPROVAL
        if verdict.verdict == VerdictType.APPROVE
        else NodeStatus.CHANGES_REQUESTED
    )
    for snode in soul_nodes:
        existing = state.nodes.get(snode.id)
        if existing is None:
            state.nodes[snode.id] = NodeRuntimeState(
                node_id=snode.id,
                status=target_status,
                active_role="spec_writer",
                last_verdict=verdict.verdict,
                last_score=verdict.score,
            )
        else:
            existing.status = target_status
            existing.last_verdict = verdict.verdict
            existing.last_score = verdict.score

    state.last_soul_audit_sha = soul_sha
    state.last_soul_audit_verdict = verdict.verdict
    state.last_soul_audit_score = verdict.score
    state.token_usage["claude"].input_tokens += judge_usage.input_tokens
    state.token_usage["claude"].output_tokens += judge_usage.output_tokens
    state_store.save_state(state)

    state_store.append_event(
        PipelineEvent(
            level="success" if verdict.verdict == VerdictType.APPROVE else "warn",
            window_index=state.elephant.window_index,
            role="claude-judge",
            event_type="SOUL_CLAUDE_FINAL_AUDIT",
            message=(
                f"Final Claude Soul audit #{attempt}: {verdict.verdict.value} "
                f"({verdict.score}/100) [sha={soul_sha}]."
            ),
            meta={
                "attempt": attempt,
                "verdict": verdict.verdict.value,
                "score": verdict.score,
                "soul_sha": soul_sha,
                "blocking_issues": verdict.blocking_issues,
            },
        )
    )
    return verdict, soul_sha


def approve_spec(
    state_store: StateStore,
    *,
    repo_dir: Path | str | None = None,
    config: PipelineConfig | None = None,
    judge: ClaudeJudgeProtocol | None = None,
    require_claude_pass: bool = True,
) -> PipelineState:
    """Human approval gate unlocking Phase 2 (Bones), optionally running final Claude audit."""
    if require_claude_pass and judge is not None and repo_dir is not None and config is not None:
        verdict, _ = run_soul_final_claude_audit(
            repo_dir=repo_dir,
            config=config,
            judge=judge,
            state_store=state_store,
        )
        if verdict.verdict != VerdictType.APPROVE:
            issues = "; ".join(verdict.blocking_issues) or verdict.summary
            raise RuntimeError(
                f"Final Claude Soul audit rejected approval ({verdict.verdict.value}, {verdict.score}/100): {issues}"
            )

    state = state_store.load_state()
    if state is None:
        raise RuntimeError("No pipeline state found. Run `spec` or `audit-soul` phase first.")
    if (
        require_claude_pass
        and state.last_soul_audit_verdict is not None
        and state.last_soul_audit_verdict != VerdictType.APPROVE
    ):
        raise RuntimeError(
            f"Cannot approve Soul: last Claude audit verdict was "
            f"{state.last_soul_audit_verdict.value} ({state.last_soul_audit_score}/100). "
            "Fix issues and re-run `app-factory audit-soul`."
        )

    state.spec_approved = True
    state.phase_label = "bones"
    for rt in state.nodes.values():
        if rt.status == NodeStatus.AWAITING_APPROVAL:
            rt.status = NodeStatus.DONE
    state.elephant.phase = OrchestratorPhase.IDLE
    state_store.save_state(state)
    state_store.append_event(
        PipelineEvent(
            level="success",
            window_index=state.elephant.window_index,
            role="human",
            event_type="SPEC_APPROVED",
            message="Human approved specification. Unlocked Phase 2 (Bones: Rigid Graph & Dynamic Team).",
            meta={
                "soul_sha": state.last_soul_audit_sha,
                "claude_score": state.last_soul_audit_score,
            },
        )
    )
    return state
