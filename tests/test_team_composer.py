"""Tests for Phase 2 (Bones): approval gate, dynamic team limits, and full node coverage."""

from pathlib import Path

import pytest

from orchestrator.agents.bones_pipeline import enforce_roster_constraints, run_bones_phase
from orchestrator.config import PipelineConfig
from orchestrator.models import (
    DynamicRoleDef,
    GraphLayer,
    GraphNode,
    PipelineState,
    ProjectGraph,
    TeamRoster,
)
from orchestrator.state_store import StateStore


def test_enforce_roster_constraints_clamps_agents_and_assigns_nodes() -> None:
    cfg = PipelineConfig()
    cfg.team_limits.max_total_agents = 4
    cfg.team_limits.max_parallel_workers = 2

    graph = ProjectGraph(
        project_name="app",
        nodes=[
            GraphNode(
                id="n1",
                title="API 1",
                layer=GraphLayer.MEAT,
                module_id="api",
                description="API 1",
            ),
            GraphNode(
                id="n2",
                title="UI 1",
                layer=GraphLayer.MEAT,
                module_id="web",
                description="UI 1",
            ),
        ],
    )
    raw = TeamRoster(
        generated_from_spec_sha="abc123",
        roles=[
            DynamicRoleDef(
                role_id="backend",
                title="Backend",
                count=5,
                assigned_modules=["api"],
                prompt_file="prompts/generated/backend.md",
            ),
            DynamicRoleDef(
                role_id="frontend",
                title="Frontend",
                count=3,
                assigned_modules=["web"],
                prompt_file="prompts/generated/frontend.md",
            ),
        ],
    )

    enforced = enforce_roster_constraints(raw, graph, cfg)
    total_count = sum(r.count for r in enforced.roles)
    assert total_count <= cfg.team_limits.max_total_agents
    assert any(r.is_qa for r in enforced.roles)
    assert all(n.assigned_role is not None for n in graph.nodes)
    assert enforced.judge.provider == "anthropic"
    assert enforced.judge.isolated_context is True


def test_bones_refuses_to_run_before_spec_approval(tmp_path: Path) -> None:
    cfg = PipelineConfig()
    store = StateStore(tmp_path / ".pipeline-state")
    store.save_state(PipelineState(project_name="unapproved", spec_approved=False))

    with pytest.raises(RuntimeError, match="must be approved"):
        run_bones_phase(
            repo_dir=tmp_path,
            config=cfg,
            gemini=None,  # type: ignore[arg-type]
            judge=None,   # type: ignore[arg-type]
            state_store=store,
        )
