"""Rigid DAG validation, topological ordering, runnable selection, and spec validation."""

from __future__ import annotations

import re
from collections import deque

from orchestrator.models import GraphNode, NodeStatus, PipelineState, ProjectGraph


class DagValidationError(ValueError):
    """Raised when the project graph contains duplicates, missing refs, or cycles."""


MANDATORY_SPEC_SECTIONS: tuple[tuple[str, str], ...] = (
    ("Objective", r"^##\s+Objective\b"),
    ("Contracts & Tech Stack", r"^##\s+Contracts(?:\s*&\s*Tech Stack)?\b"),
    ("Commands", r"^##\s+Commands\b"),
    ("Project Structure", r"^##\s+Project Structure\b"),
    ("Testing Strategy", r"^##\s+Testing Strategy\b"),
    ("Boundaries", r"^##\s+Boundaries\b"),
    ("Success Criteria", r"^##\s+Success Criteria\b"),
)


def validate_spec_markdown(content: str) -> list[str]:
    """Return list of missing mandatory section titles in a module specification."""
    missing: list[str] = []
    for title, pattern in MANDATORY_SPEC_SECTIONS:
        if not re.search(pattern, content, flags=re.MULTILINE | re.IGNORECASE):
            missing.append(title)
    return missing


def validate_dag(graph: ProjectGraph) -> list[str]:
    """Validate node IDs, dependency references, and acyclicity via Kahn's algorithm.

    Returns topological build_order of node IDs.
    """
    node_map: dict[str, GraphNode] = {}
    for node in graph.nodes:
        if node.id in node_map:
            raise DagValidationError(f"Duplicate node id detected: '{node.id}'")
        node_map[node.id] = node

    in_degree: dict[str, int] = {node_id: 0 for node_id in node_map}
    dependents: dict[str, list[str]] = {node_id: [] for node_id in node_map}

    for node in graph.nodes:
        seen_deps: set[str] = set()
        for dep in node.depends_on:
            if dep == node.id:
                raise DagValidationError(f"Self-dependency detected on node '{node.id}'")
            if dep not in node_map:
                raise DagValidationError(
                    f"Node '{node.id}' depends on unknown node '{dep}'"
                )
            if dep in seen_deps:
                continue
            seen_deps.add(dep)
            in_degree[node.id] += 1
            dependents[dep].append(node.id)

    queue: deque[str] = deque(sorted(nid for nid, deg in in_degree.items() if deg == 0))
    build_order: list[str] = []

    while queue:
        current = queue.popleft()
        build_order.append(current)
        for nxt in sorted(dependents[current]):
            in_degree[nxt] -= 1
            if in_degree[nxt] == 0:
                queue.append(nxt)

    if len(build_order) != len(node_map):
        cycle_nodes = sorted(nid for nid, deg in in_degree.items() if deg > 0)
        raise DagValidationError(
            f"Cycle detected in PROJECT_GRAPH involving nodes: {', '.join(cycle_nodes)}"
        )

    return build_order


def get_runnable_nodes(graph: ProjectGraph, state: PipelineState) -> list[GraphNode]:
    """Return PENDING nodes whose dependencies are all DONE.

    Nodes depending on BLOCKED nodes stay unrunnable, while independent branches continue.
    """
    runnable: list[GraphNode] = []
    for node in graph.nodes:
        runtime = state.nodes.get(node.id)
        if runtime is None or runtime.status != NodeStatus.PENDING:
            continue
        deps_done = all(
            (dep_state := state.nodes.get(dep_id)) is not None
            and dep_state.status == NodeStatus.DONE
            for dep_id in node.depends_on
        )
        if deps_done:
            runnable.append(node)
    return runnable


def is_pipeline_finished(graph: ProjectGraph, state: PipelineState) -> bool:
    """Return True when all nodes are DONE or BLOCKED (or blocked transitively) and no minnows run."""
    if state.elephant.active_minnows:
        return False
    terminal = {NodeStatus.DONE, NodeStatus.BLOCKED}
    if all(
        (rt := state.nodes.get(n.id)) is not None and rt.status in terminal
        for n in graph.nodes
    ):
        return True
    # Also finished if no node is IN_PROGRESS/CHANGES_REQUESTED and nothing is runnable
    active_or_retry = {NodeStatus.IN_PROGRESS, NodeStatus.CHANGES_REQUESTED}
    has_active = any(
        (rt := state.nodes.get(n.id)) is not None and rt.status in active_or_retry
        for n in graph.nodes
    )
    if has_active:
        return False
    return len(get_runnable_nodes(graph, state)) == 0
