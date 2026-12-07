"""Tests for Antigravity internal quota Claude Judge backends and factory selection."""

from __future__ import annotations

import json
import re
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from orchestrator.config import PipelineConfig, load_config
from orchestrator.llm.claude_judge import (
    AgyCliJudgeClient,
    AntigravityInternalJudgeClient,
    ClaudeJudgeClient,
    create_judge_client,
)
from orchestrator.models import AcceptanceCriterion, GraphLayer, GraphNode, VerdictType


def test_create_judge_client_selection_order(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    cfg = PipelineConfig()

    # 1. agy CLI takes precedence when present
    monkeypatch.setattr("orchestrator.llm.claude_judge.shutil.which", lambda name: "C:/bin/agy.exe" if name == "agy" else None)
    monkeypatch.delenv("ANTIGRAVITY_LS_ADDRESS", raising=False)
    monkeypatch.delenv("ANTIGRAVITY_CSRF_TOKEN", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    client1 = create_judge_client(cfg, repo_dir=tmp_path)
    assert isinstance(client1, AgyCliJudgeClient)

    # 2. Without agy CLI, Antigravity internal ConversationService is selected
    monkeypatch.setattr("orchestrator.llm.claude_judge.shutil.which", lambda name: None)
    monkeypatch.setenv("ANTIGRAVITY_LS_ADDRESS", "127.0.0.1:51234")
    monkeypatch.setenv("ANTIGRAVITY_CSRF_TOKEN", "csrf-secret")
    client2 = create_judge_client(cfg, repo_dir=tmp_path)
    assert isinstance(client2, AntigravityInternalJudgeClient)
    assert client2.antigravity_model == "Claude Sonnet 5.5 (thinking)"

    # 3. Without Antigravity env, falls back to ANTHROPIC_API_KEY if enabled
    monkeypatch.delenv("ANTIGRAVITY_LS_ADDRESS", raising=False)
    monkeypatch.delenv("ANTIGRAVITY_CSRF_TOKEN", raising=False)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-anthropic-key")
    client3 = create_judge_client(cfg, repo_dir=tmp_path)
    assert isinstance(client3, ClaudeJudgeClient)

    # 4. Fails clearly when fallback disabled or no credentials available
    cfg.verification.fallback_to_anthropic_api = False
    with pytest.raises(RuntimeError, match="No Claude Judge backend available"):
        create_judge_client(cfg, repo_dir=tmp_path)


def test_antigravity_internal_judge_client_http_flow_and_isolation(tmp_path: Path) -> None:
    recorded_requests: list[dict[str, Any]] = []
    poll_counter = {"count": 0}

    class MockHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            recorded_requests.append(
                {
                    "path": self.path,
                    "headers": {k.lower(): v for k, v in self.headers.items()},
                    "body": body,
                }
            )

            if self.path.endswith("/CreateConversation"):
                prompt_text = body["prompt"][0]["text"]
                match = re.search(r"to `([^`]+\.json)`", prompt_text)
                assert match is not None, "Prompt must specify verdict output file path"
                verdict_path = Path(match.group(1))
                verdict_path.parent.mkdir(parents=True, exist_ok=True)
                verdict_payload = {
                    "verdict": "APPROVE",
                    "score": 95,
                    "summary": "Verified via Antigravity internal Claude quota.",
                    "criteria_results": [
                        {"id": "AC-1", "passed": True, "evidence": "All checks passed"}
                    ],
                    "blocking_issues": [],
                    "suggestions": ["None"],
                }
                verdict_path.write_text(json.dumps(verdict_payload), encoding="utf-8")
                resp = {"conversation": {"id": "conv-iso-1"}}
            elif self.path.endswith("/GetConversation"):
                poll_counter["count"] += 1
                state = "RUN_STATE_RUNNING" if poll_counter["count"] == 1 else "RUN_STATE_IDLE"
                resp = {"conversation": {"id": "conv-iso-1", "state": {"runState": state}}}
            elif self.path.endswith("/UpdateConversation"):
                resp = {"conversation": {"id": "conv-iso-1", "annotations": {"archived": True}}}
            else:
                self.send_response(404)
                self.end_headers()
                return

            encoded = json.dumps(resp).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

    server = ThreadingHTTPServer(("127.0.0.1", 0), MockHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        host, port = server.server_address
        client = AntigravityInternalJudgeClient(
            ls_address=f"{host}:{port}",
            csrf_token="csrf-123",
            project_id="proj-abc",
            antigravity_model="Claude Sonnet 5.5 (thinking)",
            repo_dir=tmp_path,
            timeout_seconds=10,
            poll_interval_seconds=0.05,
        )

        # Test audit_specification
        spec_verdict, _ = client.audit_specification(
            model="ignored-api-model",
            capability_map_yaml="project_name: demo\nmodules: []",
            specs_by_module={"core": "## Objective\nTest"},
            system_prompt="Audit spec",
            soul_context="### GLOSSARY.md\n**Item**: Entity.",
        )
        assert spec_verdict.verdict == VerdictType.APPROVE
        assert spec_verdict.score == 95
        assert spec_verdict.verifier_engine == "antigravity_internal_claude"
        assert spec_verdict.model == "Claude Sonnet 5.5 (thinking)"

        # Verify CreateConversation headers, payload, and UpdateConversation archival
        create_req = recorded_requests[0]
        assert create_req["headers"]["connect-protocol-version"] == "1"
        assert create_req["headers"]["x-antigravity-csrf-token"] == "csrf-123"
        assert create_req["body"]["model"] == "Claude Sonnet 5.5 (thinking)"
        assert create_req["body"]["projectId"] == "proj-abc"
        assert "isolated" in create_req["body"]["tags"]
        assert recorded_requests[-1]["path"].endswith("/UpdateConversation")
        assert recorded_requests[-1]["body"]["annotations"]["archived"] is True

        # Temp verdict files must be cleaned up
        reviews_dir = tmp_path / ".pipeline-state" / "reviews"
        assert list(reviews_dir.glob(".ag-judge-*.json")) == []

        # Test judge_node and context isolation guard
        poll_counter["count"] = 0
        node = GraphNode(
            id="meat-core",
            title="Implement core",
            layer=GraphLayer.MEAT,
            module_id="core",
            description="Core logic",
            acceptance_criteria=[
                AcceptanceCriterion(id="AC-1", statement="Passes", check="pytest -q")
            ],
        )
        node_verdict, _ = client.judge_node(
            model="ignored",
            node=node,
            spec_md="## Objective\nCore",
            zeroshot_plan_md="plan",
            git_diff="+def f(): pass",
            qa_report="1 passed",
            changed_files=["src/core.py"],
            attempt=2,
            system_prompt="Verify node",
        )
        assert node_verdict.attempt == 2
        assert node_verdict.verdict == VerdictType.APPROVE

        with pytest.raises(ValueError, match="Context isolation violation"):
            client.judge_node(
                model="ignored",
                node=node,
                spec_md="",
                zeroshot_plan_md="",
                git_diff="",
                qa_report="",
                changed_files=[],
                attempt=1,
                system_prompt="Verify",
                worker_thoughts="forbidden",
            )
    finally:
        server.shutdown()
        server.server_close()


def test_agy_cli_judge_client_parses_structured_output(monkeypatch: pytest.MonkeyPatch) -> None:
    captured_cmd: list[str] = []

    def fake_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        captured_cmd.extend(cmd)
        payload = {
            "status": "SUCCESS",
            "structured_output": {
                "verdict": "APPROVE",
                "score": 91,
                "summary": "Verified via agy CLI.",
                "criteria_results": [
                    {"id": "AC-1", "passed": True, "evidence": "Test passed"}
                ],
                "blocking_issues": [],
                "suggestions": [],
            },
            "usage": {"input_tokens": 321, "output_tokens": 77},
        }
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(payload), stderr="")

    monkeypatch.setattr("orchestrator.llm.claude_judge.subprocess.run", fake_run)
    client = AgyCliJudgeClient(
        antigravity_model="Claude Sonnet 5.5 (thinking)",
        agy_executable="agy",
    )
    verdict, usage = client.audit_specification(
        model="ignored",
        capability_map_yaml="project_name: demo",
        specs_by_module={"core": "## Objective\nOk"},
        system_prompt="Audit",
    )
    assert verdict.verdict == VerdictType.APPROVE
    assert verdict.score == 91
    assert verdict.verifier_engine == "agy_cli_claude"
    assert verdict.model == "Claude Sonnet 5.5 (thinking)"
    assert usage.input_tokens == 321
    assert usage.output_tokens == 77
    assert "--json-schema" in captured_cmd
    assert "Claude Sonnet 5.5 (thinking)" in captured_cmd


def test_load_config_parses_antigravity_judge_settings(tmp_path: Path) -> None:
    cfg_file = tmp_path / "pipeline.config.yaml"
    cfg_file.write_text(
        """
project_name: "quota-demo"
verification:
  judge_backend: "antigravity_internal"
  antigravity_judge_model: "Claude Opus 5.5 (thinking)"
  fallback_to_anthropic_api: false
""".strip(),
        encoding="utf-8",
    )
    cfg = load_config(cfg_file)
    assert cfg.verification.judge_backend == "antigravity_internal"
    assert cfg.verification.antigravity_judge_model == "Claude Opus 5.5 (thinking)"
    assert cfg.verification.fallback_to_anthropic_api is False
