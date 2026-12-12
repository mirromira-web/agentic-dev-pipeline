"""Tests for Antigravity 300k/Zero-Stop guard plugin, transcript token reader, and rollover CLI."""

from __future__ import annotations

import json
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from typer.testing import CliRunner

from orchestrator.agents.elephant import (
    open_rollover_antigravity_chat,
    read_antigravity_transcript_tokens,
)
from orchestrator.cli import app
from orchestrator.models import (
    GraphLayer,
    GraphNode,
    HandoffSnapshot,
    NodeRuntimeState,
    NodeStatus,
    OrchestratorPhase,
    PipelineEvent,
    PipelineState,
    ProjectGraph,
)
from orchestrator.state_store import StateStore

GUARD_SCRIPT = Path(__file__).resolve().parent.parent / "plugins" / "app-factory-guard" / "scripts" / "guard.mjs"


def _seed_target_project(
    repo_dir: Path,
    *,
    phase_label: str = "meat",
    spec_approved: bool = True,
    node_status: NodeStatus = NodeStatus.PENDING,
    soft_drain: int = 300000,
) -> StateStore:
    repo_dir.mkdir(parents=True, exist_ok=True)
    (repo_dir / "pipeline.config.yaml").write_text(
        f'project_name: "demo-app"\norchestrator_context:\n  soft_drain_tokens: {soft_drain}\n  hard_cap_tokens: 400000\n',
        encoding="utf-8",
    )
    store = StateStore(repo_dir / ".pipeline-state")
    node = GraphNode(
        id="impl-core",
        title="Implement core",
        layer=GraphLayer.MEAT,
        module_id="core",
        description="Core logic",
    )
    state = PipelineState(
        project_name="demo-app",
        phase_label=phase_label,  # type: ignore[arg-type]
        spec_approved=spec_approved,
        bones_ready=True,
        graph=ProjectGraph(project_name="demo-app", nodes=[node]),
        nodes={"impl-core": NodeRuntimeState(node_id="impl-core", status=node_status)},
    )
    store.save_state(state)
    return store


def _write_transcript(path: Path, tokens: int, assistant_text: str = "Working...") -> None:
    lines = [
        json.dumps({"type": "USER_INPUT", "content": "Continue build"}),
        json.dumps(
            {
                "type": "PLANNER_RESPONSE",
                "input_tokens": max(1, tokens - 1000),
                "cache_read_tokens": 1000 if tokens > 1000 else 0,
                "content": assistant_text,
            }
        ),
    ]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _run_guard(payload: dict[str, Any]) -> dict[str, Any]:
    res = subprocess.run(
        ["node", str(GUARD_SCRIPT)],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    return json.loads(res.stdout.strip())


def test_read_antigravity_transcript_tokens(tmp_path: Path) -> None:
    missing = tmp_path / "missing.jsonl"
    assert read_antigravity_transcript_tokens(transcript_path=missing) == 0

    normal = tmp_path / "normal.jsonl"
    _write_transcript(normal, 123456)
    assert read_antigravity_transcript_tokens(transcript_path=normal) == 123456

    # Large file > 512 KB triggers tail reader
    large = tmp_path / "large.jsonl"
    filler = json.dumps({"type": "GENERIC", "content": "x" * 2048})
    with large.open("w", encoding="utf-8") as fh:
        for _ in range(320):
            fh.write(filler + "\n")
        fh.write(
            json.dumps(
                {
                    "type": "PLANNER_RESPONSE",
                    "input_tokens": 250000,
                    "cache_read_tokens": 65000,
                }
            )
            + "\n"
        )
    assert large.stat().st_size > 512 * 1024
    assert read_antigravity_transcript_tokens(transcript_path=large) == 315000


def test_open_rollover_antigravity_chat_native_mode_uses_pro_and_rules(tmp_path: Path) -> None:
    captured: list[dict[str, Any]] = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            captured.append(body)
            encoded = json.dumps({"conversation": {"id": "conv-native-2"}}).encode("utf-8")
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
            reason="context_rollover_300k",
            completed_node_ids=["node-1"],
            blocked_node_ids=[],
            pending_node_ids=["node-2"],
            compact_summary="Window #1 closed at 305k tokens.",
        )
        conv_id = open_rollover_antigravity_chat(
            handoff=snap,
            project_name="astro-mento",
            repo_dir=tmp_path,
            ls_address=f"{host}:{port}",
            csrf_token="csrf-test",
            project_id="proj-astro",
            execution_mode="antigravity_native",
        )
        assert conv_id == "conv-native-2"
        body = captured[0]
        assert body["model"] == "pro"
        prompt_text = body["prompt"][0]["text"]
        assert "Elephant & Minnows" in prompt_text
        assert "300k Soft Drain & Rollover" in prompt_text
        assert "Zero-Stop Autonomy" in prompt_text
        assert "app-factory rollover" in prompt_text
        assert "[HUMAN_BLOCKER]" in prompt_text
    finally:
        server.shutdown()
        server.server_close()


def test_cli_check_context_and_rollover_dry_run(tmp_path: Path) -> None:
    store = _seed_target_project(tmp_path)
    runner = CliRunner()

    res_under = runner.invoke(
        app,
        ["check-context", "--repo-dir", str(tmp_path), "--tokens", "150000", "--json"],
    )
    assert res_under.exit_code == 0, res_under.output
    data_under = json.loads(res_under.stdout)
    assert data_under["phase"] in {"IDLE", "DISPATCHING"}
    assert data_under["can_dispatch"] is True
    assert data_under["should_drain"] is False

    res_over = runner.invoke(
        app,
        ["check-context", "--repo-dir", str(tmp_path), "--tokens", "305000", "--json"],
    )
    assert res_over.exit_code == 0, res_over.output
    data_over = json.loads(res_over.stdout)
    assert data_over["phase"] == "DRAINING"
    assert data_over["can_dispatch"] is False
    assert data_over["should_drain"] is True

    res_roll = runner.invoke(
        app,
        ["rollover", "--repo-dir", str(tmp_path), "--tokens", "310000", "--dry-run"],
    )
    assert res_roll.exit_code == 0, res_roll.output
    roll_data = json.loads(res_roll.stdout)
    assert roll_data["window_index"] == 1
    assert roll_data["next_window_index"] == 2
    assert store.handoff_file.is_file()
    state_after = store.load_state()
    assert state_after is not None
    assert state_after.elephant.phase == OrchestratorPhase.ROLLOVER
    assert len(state_after.elephant.rollover_history) == 1
    assert any(e.event_type == "CONTEXT_ROLLOVER" for e in store.read_events())


def test_guard_mjs_non_app_factory_returns_empty(tmp_path: Path) -> None:
    out = _run_guard(
        {
            "hookEventName": "Stop",
            "cwd": str(tmp_path),
            "workspacePaths": [str(tmp_path)],
            "terminationReason": "NO_TOOL_CALL",
            "fullyIdle": True,
        }
    )
    assert out == {}


def test_guard_mjs_pre_invocation_and_pre_tool_use(tmp_path: Path) -> None:
    repo = tmp_path / "target-app"
    store = _seed_target_project(repo)
    transcript = tmp_path / "transcript.jsonl"
    art_dir = tmp_path / "artifacts"

    # Under 300k -> syncs state, no injectSteps
    _write_transcript(transcript, 120000)
    out_under = _run_guard(
        {
            "hookEventName": "PreInvocation",
            "conversationId": "conv-1",
            "cwd": str(repo),
            "workspacePaths": [str(repo)],
            "transcriptPath": str(transcript),
            "artifactDirectoryPath": str(art_dir),
        }
    )
    assert out_under == {}
    st = store.load_state()
    assert st is not None and st.elephant.session_context_tokens == 120000

    # Over 300k -> injects drain systemMessage once (debounced on 2nd call)
    _write_transcript(transcript, 305000)
    out_over_1 = _run_guard(
        {
            "hookEventName": "PreInvocation",
            "conversationId": "conv-1",
            "cwd": str(repo),
            "workspacePaths": [str(repo)],
            "transcriptPath": str(transcript),
            "artifactDirectoryPath": str(art_dir),
        }
    )
    assert "injectSteps" in out_over_1
    assert "300k" in out_over_1["injectSteps"][0]["systemMessage"]["systemMessage"]
    st2 = store.load_state()
    assert st2 is not None and st2.elephant.phase == OrchestratorPhase.DRAINING

    out_over_2 = _run_guard(
        {
            "hookEventName": "PreInvocation",
            "conversationId": "conv-1",
            "cwd": str(repo),
            "workspacePaths": [str(repo)],
            "transcriptPath": str(transcript),
            "artifactDirectoryPath": str(art_dir),
        }
    )
    assert out_over_2 == {}

    # PreToolUse invoke_subagent >= 300k -> deny
    deny_res = _run_guard(
        {
            "hookEventName": "PreToolUse",
            "conversationId": "conv-1",
            "cwd": str(repo),
            "workspacePaths": [str(repo)],
            "transcriptPath": str(transcript),
            "artifactDirectoryPath": str(art_dir),
            "toolCall": {"id": "t1", "name": "invoke_subagent", "args": {"Role": "Worker"}},
        }
    )
    assert deny_res["decision"] == "deny"

    # PreToolUse run_command without timeout -> overwrite NotificationTimeoutSeconds=180
    cmd_res = _run_guard(
        {
            "hookEventName": "PreToolUse",
            "conversationId": "conv-1",
            "cwd": str(repo),
            "workspacePaths": [str(repo)],
            "transcriptPath": str(transcript),
            "artifactDirectoryPath": str(art_dir),
            "toolCall": {"id": "t2", "name": "run_command", "args": {"CommandLine": "pytest -q"}},
        }
    )
    assert cmd_res == {"decision": "allow", "overwrite": {"NotificationTimeoutSeconds": 180}}

    # PreToolUse run_command with IsDaemon=true -> allow without overwrite
    daemon_res = _run_guard(
        {
            "hookEventName": "PreToolUse",
            "conversationId": "conv-1",
            "cwd": str(repo),
            "workspacePaths": [str(repo)],
            "transcriptPath": str(transcript),
            "artifactDirectoryPath": str(art_dir),
            "toolCall": {
                "id": "t3",
                "name": "run_command",
                "args": {"CommandLine": "postgres", "IsDaemon": True},
            },
        }
    )
    assert daemon_res == {"decision": "allow"}


def test_guard_mjs_stop_hook_enforces_zero_stop_and_allows_valid_exits(tmp_path: Path) -> None:
    repo = tmp_path / "target-app"
    store = _seed_target_project(repo)
    transcript = tmp_path / "transcript.jsonl"
    art_dir = tmp_path / "artifacts"

    # Active meat phase without [HUMAN_BLOCKER] -> force continue
    _write_transcript(transcript, 150000, "Промежуточный отчёт по волне 1.")
    res_block = _run_guard(
        {
            "hookEventName": "Stop",
            "conversationId": "conv-stop",
            "cwd": str(repo),
            "workspacePaths": [str(repo)],
            "transcriptPath": str(transcript),
            "artifactDirectoryPath": str(art_dir),
            "terminationReason": "NO_TOOL_CALL",
            "fullyIdle": True,
            "continuationActive": False,
        }
    )
    assert res_block["decision"] == "continue"

    # USER_CANCELED -> allow stop
    res_cancel = _run_guard(
        {
            "hookEventName": "Stop",
            "conversationId": "conv-stop",
            "cwd": str(repo),
            "workspacePaths": [str(repo)],
            "transcriptPath": str(transcript),
            "artifactDirectoryPath": str(art_dir),
            "terminationReason": "USER_CANCELED",
            "fullyIdle": True,
        }
    )
    assert res_cancel == {}

    # With [HUMAN_BLOCKER] -> allow stop
    _write_transcript(transcript, 150000, "[HUMAN_BLOCKER] Нужен API-ключ от пользователя.")
    res_human = _run_guard(
        {
            "hookEventName": "Stop",
            "conversationId": "conv-stop",
            "cwd": str(repo),
            "workspacePaths": [str(repo)],
            "transcriptPath": str(transcript),
            "artifactDirectoryPath": str(art_dir),
            "terminationReason": "NO_TOOL_CALL",
            "fullyIdle": True,
            "continuationActive": False,
        }
    )
    assert res_human == {}

    # After ROLLOVER_CHAT_OPENED for same conversationId -> allow stop even at >=300k
    _write_transcript(transcript, 310000, "Открыл новое окно.")
    store.append_event(
        PipelineEvent(
            level="info",
            window_index=1,
            role="elephant",
            event_type="ROLLOVER_CHAT_OPENED",
            message="Opened Window #2",
            meta={"from_conversation_id": "conv-stop", "new_conversation_id": "conv-2"},
        )
    )
    res_rollover = _run_guard(
        {
            "hookEventName": "Stop",
            "conversationId": "conv-stop",
            "cwd": str(repo),
            "workspacePaths": [str(repo)],
            "transcriptPath": str(transcript),
            "artifactDirectoryPath": str(art_dir),
            "terminationReason": "NO_TOOL_CALL",
            "fullyIdle": True,
            "continuationActive": False,
        }
    )
    assert res_rollover == {}

    # When phase_label == "completed" -> allow stop
    repo_done = tmp_path / "done-app"
    _seed_target_project(repo_done, phase_label="completed", node_status=NodeStatus.DONE)
    _write_transcript(transcript, 150000, "Всё готово.")
    res_done = _run_guard(
        {
            "hookEventName": "Stop",
            "conversationId": "conv-done",
            "cwd": str(repo_done),
            "workspacePaths": [str(repo_done)],
            "transcriptPath": str(transcript),
            "artifactDirectoryPath": str(art_dir),
            "terminationReason": "NO_TOOL_CALL",
            "fullyIdle": True,
            "continuationActive": False,
        }
    )
    assert res_done == {}
