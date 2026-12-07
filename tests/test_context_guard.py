"""Tests for 400k Elephant ContextWindowGuard Drain & Rollover and ToolSandbox boundaries."""

from pathlib import Path

import pytest

from orchestrator.context_guard import ContextWindowGuard
from orchestrator.models import (
    MinnowReceipt,
    NodeRuntimeState,
    NodeStatus,
    OrchestratorPhase,
    PipelineState,
    VerdictType,
)
from orchestrator.tools import SandboxViolationError, ToolSandbox


def test_context_guard_400k_drain_and_rollover() -> None:
    guard = ContextWindowGuard(
        window_index=1,
        soft_drain_tokens=360000,
        hard_cap_tokens=400000,
        max_parallel_workers=3,
    )
    assert guard.can_dispatch()

    # Dispatch two active minnows while below threshold
    guard.register_minnow("node-a", "backend-api", "backend-api#1")
    guard.register_minnow("node-b", "frontend-ui", "frontend-ui#1")
    assert len(guard.active_minnows) == 2

    # Push Elephant context across the 360k drain threshold (toward 400k cap)
    phase = guard.record_tokens(365000)
    assert phase == OrchestratorPhase.DRAINING
    assert guard.can_dispatch() is False
    assert guard.ready_for_rollover() is False  # in-flight minnows still running!

    # Attempting to dispatch another node while DRAINING must be refused
    with pytest.raises(RuntimeError, match="Cannot dispatch"):
        guard.register_minnow("node-c", "qa", "qa#1")

    # Finish first minnow -> still waiting for second
    guard.finish_minnow(
        MinnowReceipt(
            node_id="node-a",
            role_id="backend-api",
            worker_instance="backend-api#1",
            status=NodeStatus.DONE,
            diff_summary="ok",
            test_passed=True,
            judge_verdict=VerdictType.APPROVE,
            judge_score=95,
        )
    )
    assert guard.ready_for_rollover() is False

    # Finish second minnow -> now ready for rollover!
    guard.finish_minnow(
        MinnowReceipt(
            node_id="node-b",
            role_id="frontend-ui",
            worker_instance="frontend-ui#1",
            status=NodeStatus.DONE,
            diff_summary="x" * 5000,  # verify compact truncation
            test_passed=True,
            judge_verdict=VerdictType.APPROVE,
            judge_score=92,
        )
    )
    assert len(guard.receipts_in_window[-1].diff_summary) <= 2048
    assert guard.ready_for_rollover() is True

    state = PipelineState(
        project_name="demo",
        nodes={
            "node-a": NodeRuntimeState(node_id="node-a", status=NodeStatus.DONE),
            "node-b": NodeRuntimeState(node_id="node-b", status=NodeStatus.DONE),
            "node-c": NodeRuntimeState(node_id="node-c", status=NodeStatus.PENDING),
        },
    )
    handoff = guard.build_handoff(state)
    assert guard.phase == OrchestratorPhase.ROLLOVER
    assert handoff.window_index == 1
    assert handoff.next_window_index == 2
    assert handoff.completed_node_ids == ["node-a", "node-b"]
    assert handoff.pending_node_ids == ["node-c"]
    assert len(guard.rollover_history) == 1
    assert guard.rollover_history[0].tokens_at_drain == 365000


def test_tool_sandbox_blocks_traversal_and_protected_paths(tmp_path: Path) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / ".github" / "workflows").mkdir(parents=True)
    (tmp_path / ".github" / "workflows" / "ci.yml").write_text("name: ci", encoding="utf-8")
    (tmp_path / ".env").write_text("SECRET=123", encoding="utf-8")

    sandbox = ToolSandbox(root_dir=tmp_path, allowed_paths=["src/**", "tests/**"])

    msg = sandbox.write_file("src/app.py", "print('hello')\n")
    assert "Wrote" in msg
    assert "hello" in sandbox.read_file("src/app.py")

    with pytest.raises(SandboxViolationError, match="traversal"):
        sandbox.read_file("../outside.txt")

    with pytest.raises(SandboxViolationError, match="protected"):
        sandbox.write_file(".github/workflows/evil.yml", "bad")

    with pytest.raises(SandboxViolationError, match="protected"):
        sandbox.read_file(".env")

    with pytest.raises(SandboxViolationError, match="allowed_paths"):
        sandbox.write_file("README_UNALLOWED.md", "nope")
