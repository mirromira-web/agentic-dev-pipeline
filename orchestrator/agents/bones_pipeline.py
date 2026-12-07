"""Phase 2 (Bones / Кости): Rigid Project Graph, Dynamic Team Roster, and Zeroshot Setup."""

from __future__ import annotations

import hashlib
from pathlib import Path

import yaml
from pydantic import BaseModel, Field

from orchestrator.config import PipelineConfig
from orchestrator.dag import validate_dag
from orchestrator.llm.claude_judge import ClaudeJudgeProtocol
from orchestrator.llm.gemini_client import GeminiClientProtocol
from orchestrator.llm.zeroshot_adapter import write_zeroshot_artifacts
from orchestrator.models import (
    CapabilityMap,
    DynamicRoleDef,
    GraphLayer,
    JudgeRoleDef,
    JudgeVerdict,
    NodeRuntimeState,
    NodeStatus,
    OrchestratorPhase,
    PipelineEvent,
    PipelineState,
    ProjectGraph,
    TeamRoster,
)
from orchestrator.prompt_loader import load_prompt
from orchestrator.state_store import StateStore


class _RolePromptsBundle(BaseModel):
    prompts: dict[str, str] = Field(default_factory=dict)


def _compute_spec_sha(specs_dir: Path) -> str:
    h = hashlib.sha256()
    for p in sorted(specs_dir.glob("*")):
        if p.is_file() and p.suffix in {".yaml", ".yml", ".md"}:
            h.update(p.name.encode("utf-8"))
            h.update(p.read_bytes())
    return h.hexdigest()[:12]


def _load_prompt(repo_dir: Path, name: str) -> str:
    return load_prompt(repo_dir, name, fallback=f"Prompt: {name}")


def enforce_roster_constraints(
    roster: TeamRoster,
    graph: ProjectGraph,
    config: PipelineConfig,
) -> TeamRoster:
    """Clamp dynamic role counts to team_limits, verify QA exists, and cover all meat/bones nodes."""
    roles = list(roster.roles)
    if not roles:
        roles = [
            DynamicRoleDef(
                role_id="fullstack-worker",
                title="Fullstack Engineer",
                model=config.models.default_worker,
                count=1,
                assigned_modules=sorted({n.module_id for n in graph.nodes}),
                assigned_nodes=[n.id for n in graph.nodes],
                allowed_paths=["src/**", "tests/**", "specs/**"],
                prompt_file="prompts/generated/fullstack-worker.md",
                is_qa=False,
            )
        ]

    # Ensure at least one QA role exists
    if not any(r.is_qa for r in roles):
        roles.append(
            DynamicRoleDef(
                role_id="qa-verifier",
                title="QA & Test Engineer",
                model=config.models.default_qa,
                count=1,
                assigned_modules=sorted({n.module_id for n in graph.nodes}),
                assigned_nodes=[],
                allowed_paths=["tests/**"],
                prompt_file="prompts/generated/qa-verifier.md",
                is_qa=True,
            )
        )

    # Enforce max_total_agents by trimming highest counts while keeping >= 1 per role
    max_agents = config.team_limits.max_total_agents
    while sum(r.count for r in roles) > max_agents:
        trimmed = False
        for r in sorted(roles, key=lambda x: x.count, reverse=True):
            if r.count > 1:
                r.count -= 1
                trimmed = True
                break
        if not trimmed:
            # More distinct roles than max_total_agents: keep first max_agents roles (preserving QA)
            non_qa = [r for r in roles if not r.is_qa]
            qa = [r for r in roles if r.is_qa][:1]
            keep = max(1, max_agents - len(qa))
            roles = non_qa[:keep] + qa
            break

    # Ensure every non-soul node maps to a valid non-QA role
    worker_roles = [r for r in roles if not r.is_qa] or roles
    role_ids = {r.role_id for r in worker_roles}
    for idx, node in enumerate(graph.nodes):
        if node.layer == GraphLayer.SOUL:
            continue
        if not node.assigned_role or node.assigned_role not in role_ids:
            chosen = None
            for r in worker_roles:
                if node.module_id in r.assigned_modules or node.id in r.assigned_nodes:
                    chosen = r.role_id
                    break
            if chosen is None:
                chosen = worker_roles[idx % len(worker_roles)].role_id
            node.assigned_role = chosen
        for r in worker_roles:
            if r.role_id == node.assigned_role and node.id not in r.assigned_nodes:
                r.assigned_nodes.append(node.id)

    judge = JudgeRoleDef(
        model=config.models.judge,
        isolated_context=True,
    )
    return TeamRoster(
        generated_from_spec_sha=roster.generated_from_spec_sha,
        roles=roles,
        judge=judge,
    )


def run_bones_phase(
    *,
    repo_dir: Path | str,
    config: PipelineConfig,
    gemini: GeminiClientProtocol,
    judge: ClaudeJudgeProtocol,
    state_store: StateStore,
) -> tuple[ProjectGraph, TeamRoster, JudgeVerdict]:
    """Build rigid PROJECT_GRAPH.yaml, dynamic TEAM_ROSTER.yaml, and Zeroshot artifacts."""
    root = Path(repo_dir)
    specs_dir = root / "specs"
    graph_dir = root / "graph"
    prompts_gen_dir = root / "prompts" / "generated"
    graph_dir.mkdir(parents=True, exist_ok=True)
    prompts_gen_dir.mkdir(parents=True, exist_ok=True)

    state = state_store.load_state()
    if state is None or not state.spec_approved:
        raise RuntimeError(
            "Specification must be approved before Phase 2 (Bones). Run `approve` first."
        )

    cap_path = specs_dir / "CAPABILITY_MAP.yaml"
    if not cap_path.exists():
        raise FileNotFoundError(f"Missing CAPABILITY_MAP.yaml at {cap_path}")
    cap_yaml = cap_path.read_text(encoding="utf-8")
    cap_map = CapabilityMap.model_validate(yaml.safe_load(cap_yaml))

    specs_blob = "\n\n".join(
        f"### {p.name}\n{p.read_text(encoding='utf-8')}"
        for p in sorted(specs_dir.glob("SPEC-*.md"))
    )

    # 1. Generate rigid PROJECT_GRAPH (Bones + Meat nodes)
    arch_prompt = _load_prompt(root, "architect.md")
    project_graph, g_usage = gemini.generate_structured(
        model=config.models.architect,
        system_prompt=(
            f"{arch_prompt}\n\n"
            "Now generate the rigid ProjectGraph DAG with layer='bones' for core contracts/scaffolding "
            "and layer='meat' for feature implementation & tests. Every node MUST have concrete "
            "AcceptanceCriteria (AC-1..N) with Check commands."
        ),
        user_prompt=f"CAPABILITY_MAP:\n{cap_yaml}\n\nAPPROVED SPECS:\n{specs_blob[:24000]}",
        schema=ProjectGraph,
    )

    # Validate acyclicity strictly via Kahn's algorithm
    build_order = validate_dag(project_graph)

    graph_yaml_text = yaml.safe_dump(
        project_graph.model_dump(mode="json"), sort_keys=False, allow_unicode=True
    )
    graph_path = graph_dir / "PROJECT_GRAPH.yaml"
    graph_path.write_text(graph_yaml_text, encoding="utf-8")

    # 2. Dynamic Team Composer decides exact roles & worker counts AFTER spec approval
    composer_prompt = _load_prompt(root, "team_composer.md")
    spec_sha = _compute_spec_sha(specs_dir)
    raw_roster, r_usage = gemini.generate_structured(
        model=config.models.team_composer,
        system_prompt=composer_prompt,
        user_prompt=(
            f"Approved spec SHA: {spec_sha}\n"
            f"Limits: max_total_agents={config.team_limits.max_total_agents}, "
            f"max_parallel_workers={config.team_limits.max_parallel_workers}\n"
            f"Default worker model: {config.models.default_worker}, QA model: {config.models.default_qa}\n\n"
            f"PROJECT_GRAPH.yaml:\n{graph_yaml_text}\n\n"
            f"CAPABILITY_MAP.yaml:\n{cap_yaml}"
        ),
        schema=TeamRoster,
    )
    raw_roster.generated_from_spec_sha = spec_sha
    roster = enforce_roster_constraints(raw_roster, project_graph, config)

    # Re-save PROJECT_GRAPH with guaranteed role assignments
    graph_yaml_text = yaml.safe_dump(
        project_graph.model_dump(mode="json"), sort_keys=False, allow_unicode=True
    )
    graph_path.write_text(graph_yaml_text, encoding="utf-8")

    # Write role-specific generated system prompts
    for role in roster.roles:
        prompt_rel = Path(role.prompt_file)
        prompt_abs = root / prompt_rel
        prompt_abs.parent.mkdir(parents=True, exist_ok=True)
        if not prompt_abs.exists():
            prompt_abs.write_text(
                f"# Role: {role.title} (`{role.role_id}`)\n\n"
                f"You own modules: {', '.join(role.assigned_modules) or 'all assigned nodes'}.\n"
                f"Allowed write paths: {', '.join(role.allowed_paths)}.\n"
                f"Follow `specs/SPEC-<module_id>.md` strictly and ensure all AC-* criteria pass.\n",
                encoding="utf-8",
            )

    roster_path = specs_dir / "TEAM_ROSTER.yaml"
    roster_path.write_text(
        yaml.safe_dump(roster.model_dump(mode="json"), sort_keys=False, allow_unicode=True),
        encoding="utf-8",
    )

    # 3. Claude audits the dynamic roster & rigid graph
    judge_roster_prompt = _load_prompt(root, "judge_roster.md")
    roster_verdict, j_usage = judge.audit_team_roster(
        model=config.models.judge,
        graph_yaml=graph_yaml_text,
        roster=roster,
        max_total_agents=config.team_limits.max_total_agents,
        max_parallel_workers=config.team_limits.max_parallel_workers,
        system_prompt=judge_roster_prompt,
    )
    state_store.save_review("bones-roster-audit", 1, roster_verdict)

    # 4. Generate Zeroshot plans, stack, graph.json, runtime.json
    write_zeroshot_artifacts(
        repo_dir=root,
        graph=project_graph,
        roster=roster,
        base_branch=config.base_branch,
    )

    # 5. Update PipelineState ready for Meat (Elephant & Minnows)
    node_states = {
        node.id: NodeRuntimeState(
            node_id=node.id,
            status=NodeStatus.PENDING,
            active_role=node.assigned_role,
        )
        for node in project_graph.nodes
    }
    state.project_name = project_graph.project_name
    state.phase_label = "meat"
    state.bones_ready = True
    state.graph = project_graph
    state.roster = roster
    state.nodes = node_states
    state.elephant.phase = OrchestratorPhase.DISPATCHING
    state.token_usage["gemini"].input_tokens += g_usage.input_tokens + r_usage.input_tokens
    state.token_usage["gemini"].output_tokens += g_usage.output_tokens + r_usage.output_tokens
    state.token_usage["claude"].input_tokens += j_usage.input_tokens
    state.token_usage["claude"].output_tokens += j_usage.output_tokens

    state_store.save_state(state)
    state_store.append_event(
        PipelineEvent(
            level="success",
            window_index=state.elephant.window_index,
            role="team_composer",
            event_type="BONES_READY",
            message=(
                f"Rigid DAG ready ({len(build_order)} nodes). "
                f"Dynamic roster: {', '.join(f'{r.role_id} x{r.count}' for r in roster.roles)} "
                f"+ {roster.judge.role_id}. Ready for Meat phase."
            ),
        )
    )
    return project_graph, roster, roster_verdict
