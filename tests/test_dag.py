"""Tests for rigid DAG validation, runnable selection, and 7-section spec validation."""

import pytest

from orchestrator.dag import (
    DagValidationError,
    get_runnable_nodes,
    is_pipeline_finished,
    validate_dag,
    validate_spec_markdown,
)
from orchestrator.models import (
    GraphLayer,
    GraphNode,
    NodeRuntimeState,
    NodeStatus,
    PipelineState,
    ProjectGraph,
)


def _node(nid: str, deps: list[str] | None = None, layer: GraphLayer = GraphLayer.MEAT) -> GraphNode:
    return GraphNode(
        id=nid,
        title=f"Node {nid}",
        layer=layer,
        module_id="core",
        description=f"Implement {nid}",
        depends_on=deps or [],
    )


def test_validate_dag_topological_order() -> None:
    graph = ProjectGraph(
        project_name="demo",
        nodes=[
            _node("ui", deps=["api-a", "api-b"]),
            _node("api-a", deps=["bones"]),
            _node("api-b", deps=["bones"]),
            _node("bones", deps=[], layer=GraphLayer.BONES),
        ],
    )
    order = validate_dag(graph)
    assert order[0] == "bones"
    assert set(order[1:3]) == {"api-a", "api-b"}
    assert order[-1] == "ui"


def test_validate_dag_detects_cycles() -> None:
    graph = ProjectGraph(
        project_name="cyclic",
        nodes=[
            _node("a", deps=["b"]),
            _node("b", deps=["c"]),
            _node("c", deps=["a"]),
        ],
    )
    with pytest.raises(DagValidationError, match="Cycle detected"):
        validate_dag(graph)


def test_validate_dag_rejects_missing_or_duplicate() -> None:
    dup_graph = ProjectGraph(project_name="dup", nodes=[_node("a"), _node("a")])
    with pytest.raises(DagValidationError, match="Duplicate"):
        validate_dag(dup_graph)

    missing_dep = ProjectGraph(project_name="miss", nodes=[_node("a", deps=["ghost"])])
    with pytest.raises(DagValidationError, match="unknown node"):
        validate_dag(missing_dep)


def test_blocked_branch_isolation_allows_independent_branches() -> None:
    graph = ProjectGraph(
        project_name="branches",
        nodes=[
            _node("root"),
            _node("branch-a", deps=["root"]),
            _node("branch-a-child", deps=["branch-a"]),
            _node("branch-b", deps=["root"]),
        ],
    )
    state = PipelineState(
        project_name="branches",
        graph=graph,
        nodes={
            "root": NodeRuntimeState(node_id="root", status=NodeStatus.DONE),
            "branch-a": NodeRuntimeState(node_id="branch-a", status=NodeStatus.BLOCKED),
            "branch-a-child": NodeRuntimeState(node_id="branch-a-child", status=NodeStatus.PENDING),
            "branch-b": NodeRuntimeState(node_id="branch-b", status=NodeStatus.PENDING),
        },
    )
    runnable = [n.id for n in get_runnable_nodes(graph, state)]
    assert runnable == ["branch-b"]
    assert not is_pipeline_finished(graph, state)

    state.nodes["branch-b"].status = NodeStatus.DONE
    assert get_runnable_nodes(graph, state) == []
    assert is_pipeline_finished(graph, state)


def test_validate_spec_markdown_checks_all_sections() -> None:
    complete_spec = """# Spec: Auth
## Objective
Auth service.
## Contracts & Tech Stack
FastAPI + JWT.
## Commands
pytest -q
## Project Structure
src/auth/
## Testing Strategy
Unit tests.
## Boundaries
Always: test.
## Success Criteria
- AC-1 works
"""
    assert validate_spec_markdown(complete_spec) == []

    incomplete_spec = "## Objective\nOnly objective."
    missing = validate_spec_markdown(incomplete_spec)
    assert "Commands" in missing
    assert "Boundaries" in missing
    assert "Success Criteria" in missing
