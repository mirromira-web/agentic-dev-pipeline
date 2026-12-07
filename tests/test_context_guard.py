"""Tests for 400k Elephant ContextWindowGuard Drain & Rollover and ToolSandbox boundaries."""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from orchestrator.agents.elephant import ElephantOrchestrator, open_rollover_antigravity_chat
from orchestrator.agents.minnow import MinnowOutcome
from orchestrator.config import PipelineConfig
from orchestrator.context_guard import ContextWindowGuard
from orchestrator.llm.gemini_client import TokenUsage
from orchestrator.models import (
    DynamicRoleDef,
    GraphLayer,
    GraphNode,
    HandoffSnapshot,
    MinnowReceipt,
    NodeRuntimeState,
    NodeStatus,
    OrchestratorPhase,
    PipelineState,
    ProjectGraph,
    TeamRoster,
    VerdictType,
)
from orchestrator.state_store import StateStore
from orchestrator.tools import SandboxViolationError, ToolSandbox


def test_context_guard_400k_drain_and_rollover() -> None:
    guard = ContextWindowGuard(
        window_index=1,
        max_parallel_workers=3,
    )
    assert guard.soft_drain_tokens == 300000
    assert guard.hard_cap_tokens == 400000
    assert guard.can_dispatch()

    # Dispatch two active minnows while below threshold
    guard.register_minnow("node-a", "backend-api", "backend-api#1")
    guard.register_minnow("node-b", "frontend-ui", "frontend-ui#1")
    assert len(guard.active_minnows) == 2

    # Push Elephant context across the 300k drain threshold (toward 400k cap)
    phase = guard.record_tokens(305000)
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
    assert guard.rollover_history[0].tokens_at_drain == 305000


class _BarrierMinnowRunner:
    """Stub MinnowRunner proving both in-flight nodes run concurrently and finish before rollover."""

    def __init__(self) -> None:
        self.executed_nodes: list[str] = []
        self._barrier = threading.Barrier(2, timeout=5.0)
        self._lock = threading.Lock()

    def execute_node(
        self,
        *,
        node: GraphNode,
        role: DynamicRoleDef,
        qa_role: DynamicRoleDef | None,
        worker_instance: str,
        iteration_num: int,
        on_stage: Any = None,
    ) -> MinnowOutcome:
        if node.id in {"node-1", "node-2"}:
            self._barrier.wait()
        with self._lock:
            self.executed_nodes.append(node.id)
        return MinnowOutcome(
            receipt=MinnowReceipt(
                node_id=node.id,
                role_id=role.role_id,
                worker_instance=worker_instance,
                status=NodeStatus.DONE,
                diff_summary=f"Implemented {node.id}",
                test_passed=True,
                judge_verdict=VerdictType.APPROVE,
                judge_score=95,
                attempt=1,
            ),
            gemini_tokens=TokenUsage(input_tokens=100, output_tokens=50),
            claude_tokens=TokenUsage(input_tokens=50, output_tokens=20),
            verdict=None,
        )


@pytest.mark.asyncio
async def test_elephant_drains_in_flight_minnows_before_rollover_at_300k(tmp_path: Path) -> None:
    cfg = PipelineConfig()
    assert cfg.orchestrator_context.soft_drain_tokens == 300000
    assert cfg.orchestrator_context.hard_cap_tokens == 400000
    cfg.team_limits.max_parallel_workers = 2

    nodes = [
        GraphNode(
            id=f"node-{i}",
            title=f"Node {i}",
            layer=GraphLayer.MEAT,
            module_id="core",
            description=f"Implement node {i}",
            assigned_role="dev",
        )
        for i in (1, 2, 3)
    ]
    state = PipelineState(
        project_name="drain-demo",
        phase_label="meat",
        spec_approved=True,
        bones_ready=True,
        graph=ProjectGraph(project_name="drain-demo", nodes=nodes),
        roster=TeamRoster(
            generated_from_spec_sha="abc123",
            roles=[
                DynamicRoleDef(
                    role_id="dev",
                    title="Developer",
                    count=2,
                    assigned_modules=["core"],
                    assigned_nodes=["node-1", "node-2", "node-3"],
                    prompt_file="prompts/generated/dev.md",
                )
            ],
        ),
        nodes={n.id: NodeRuntimeState(node_id=n.id, status=NodeStatus.PENDING) for n in nodes},
    )
    store = StateStore(tmp_path / ".pipeline-state")
    store.save_state(state)

    runner = _BarrierMinnowRunner()
    elephant = ElephantOrchestrator(config=cfg, state_store=store, minnow_runner=runner)  # type: ignore[arg-type]

    # 2 dispatches x 160k = 320k >= 300k -> enters DRAINING after launching node-1 & node-2.
    res1 = await elephant.run_window(max_minutes=5, elephant_tokens_per_dispatch=160000)
    assert res1.status == "ROLLOVER_REQUIRED"
    assert sorted(runner.executed_nodes) == ["node-1", "node-2"]
    assert res1.handoff is not None
    assert sorted(res1.handoff.completed_node_ids) == ["node-1", "node-2"]
    assert res1.handoff.pending_node_ids == ["node-3"]
    assert store.handoff_file.is_file()

    events = store.read_events()
    drain_events = [e for e in events if e.event_type == "CONTEXT_DRAIN_STARTED"]
    assert len(drain_events) == 1
    assert drain_events[0].meta["soft_drain_tokens"] == 300000

    # Window #2 opens fresh from handoff and finishes node-3
    res2 = await elephant.run_window(max_minutes=5, elephant_tokens_per_dispatch=1200)
    assert res2.status == "COMPLETED"
    assert res2.window_index == 2
    assert runner.executed_nodes[-1] == "node-3"
    assert all(rt.status == NodeStatus.DONE for rt in res2.state.nodes.values())


def test_open_rollover_antigravity_chat_calls_conversation_service(tmp_path: Path) -> None:
    captured: list[dict[str, Any]] = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            captured.append(
                {
                    "path": self.path,
                    "headers": {k.lower(): v for k, v in self.headers.items()},
                    "body": body,
                }
            )
            encoded = json.dumps({"conversation": {"id": "conv-window-2"}}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        host, port = server.server_address
        snap = HandoffSnapshot(
            window_index=1,
            next_window_index=2,
            reason="context_rollover_400k",
            completed_node_ids=["node-1", "node-2"],
            blocked_node_ids=[],
            pending_node_ids=["node-3"],
            compact_summary="Window #1 closed at 305k tokens.",
        )
        conv_id = open_rollover_antigravity_chat(
            handoff=snap,
            project_name="drain-demo",
            repo_dir=tmp_path,
            ls_address=f"{host}:{port}",
            csrf_token="csrf-rollover",
            project_id="proj-999",
        )
        assert conv_id == "conv-window-2"
        assert len(captured) == 1
        req = captured[0]
        assert req["path"] == "/product.v1.ConversationService/CreateConversation"
        assert req["headers"]["connect-protocol-version"] == "1"
        assert req["headers"]["x-antigravity-csrf-token"] == "csrf-rollover"
        assert req["body"]["projectId"] == "proj-999"
        assert "elephant-rollover" in req["body"]["tags"]
        assert "Window #2" in req["body"]["title"]
        prompt_text = req["body"]["prompt"][0]["text"]
        assert "handoff.json" in prompt_text
        assert "node-3" in prompt_text
        assert "app-factory run-next" in prompt_text
    finally:
        server.shutdown()
        server.server_close()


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
