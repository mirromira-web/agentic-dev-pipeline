"""Tests for Antigravity internal quota Claude Judge backends and factory selection."""

from __future__ import annotations

import json
import os
import re
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from orchestrator.config import PipelineConfig, load_config, load_dotenv_files
from orchestrator.llm.claude_judge import (
    AgyCliJudgeClient,
    AntigravityInternalJudgeClient,
    ClaudeJudgeClient,
    DeepSeekJudgeClient,
    FallbackJudgeClient,
    create_judge_client,
)
from orchestrator.models import AcceptanceCriterion, GraphLayer, GraphNode, VerdictType


def test_create_judge_client_selection_order(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    cfg = PipelineConfig()

    # Clear all judge credentials up front
    monkeypatch.delenv("ANTIGRAVITY_LS_ADDRESS", raising=False)
    monkeypatch.delenv("ANTIGRAVITY_CSRF_TOKEN", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)

    # 1. agy CLI takes precedence when present
    monkeypatch.setattr("orchestrator.llm.claude_judge.shutil.which", lambda name: "C:/bin/agy.exe" if name == "agy" else None)
    client1 = create_judge_client(cfg, repo_dir=tmp_path, load_dotenv=False)
    assert isinstance(client1, AgyCliJudgeClient)

    # 2. Without agy CLI, Antigravity internal ConversationService is selected
    monkeypatch.setattr("orchestrator.llm.claude_judge.shutil.which", lambda name: None)
    monkeypatch.setenv("ANTIGRAVITY_LS_ADDRESS", "127.0.0.1:51234")
    monkeypatch.setenv("ANTIGRAVITY_CSRF_TOKEN", "csrf-secret")
    client2 = create_judge_client(cfg, repo_dir=tmp_path, load_dotenv=False)
    assert isinstance(client2, AntigravityInternalJudgeClient)
    assert client2.antigravity_model == "Claude Sonnet 5.5 (thinking)"

    # 2b. With both Antigravity LS + DEEPSEEK_API_KEY, wraps them in FallbackJudgeClient
    monkeypatch.setenv("DEEPSEEK_API_KEY", "ds-secret")
    client2b = create_judge_client(cfg, repo_dir=tmp_path, load_dotenv=False)
    assert isinstance(client2b, FallbackJudgeClient)
    assert [type(b) for b in client2b.backends] == [
        AntigravityInternalJudgeClient,
        DeepSeekJudgeClient,
    ]
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)

    # 3. Without Antigravity env, falls back to ANTHROPIC_API_KEY if enabled
    monkeypatch.delenv("ANTIGRAVITY_LS_ADDRESS", raising=False)
    monkeypatch.delenv("ANTIGRAVITY_CSRF_TOKEN", raising=False)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-anthropic-key")
    client3 = create_judge_client(cfg, repo_dir=tmp_path, load_dotenv=False)
    assert isinstance(client3, ClaudeJudgeClient)

    # 3b. With only DEEPSEEK_API_KEY set, selects DeepSeekJudgeClient
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "ds-only")
    client3b = create_judge_client(cfg, repo_dir=tmp_path, load_dotenv=False)
    assert isinstance(client3b, DeepSeekJudgeClient)
    assert client3b.deepseek_model == "deepseek-reasoner"

    # 4. Fails clearly when fallbacks are disabled and no primary is available
    cfg.verification.fallback_to_anthropic_api = False
    cfg.verification.fallback_to_deepseek_api = False
    with pytest.raises(RuntimeError, match="No Judge backend available"):
        create_judge_client(cfg, repo_dir=tmp_path, load_dotenv=False)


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


def test_deepseek_judge_client_http_flow_and_isolation() -> None:
    recorded: list[dict[str, Any]] = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            recorded.append(
                {
                    "path": self.path,
                    "headers": {k.lower(): v for k, v in self.headers.items()},
                    "body": body,
                }
            )
            verdict_json = json.dumps(
                {
                    "verdict": "APPROVE",
                    "score": 93,
                    "summary": "Verified via DeepSeek reasoner fallback.",
                    "criteria_results": [
                        {"id": "AC-1", "passed": True, "evidence": "Tests passed"}
                    ],
                    "blocking_issues": [],
                    "suggestions": [],
                }
            )
            resp = {
                "choices": [{"message": {"content": verdict_json}}],
                "usage": {"prompt_tokens": 410, "completion_tokens": 95},
            }
            encoded = json.dumps(resp).encode("utf-8")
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
        client = DeepSeekJudgeClient(
            api_key="ds-test-key",
            deepseek_model="deepseek-reasoner",
            base_url=f"http://{host}:{port}",
            max_retries=1,
        )
        verdict, usage = client.audit_specification(
            model="ignored",
            capability_map_yaml="project_name: demo",
            specs_by_module={"core": "## Objective\nTest"},
            system_prompt="Audit",
        )
        assert verdict.verdict == VerdictType.APPROVE
        assert verdict.score == 93
        assert verdict.verifier_engine == "deepseek_api_fallback"
        assert verdict.model == "deepseek-reasoner"
        assert usage.input_tokens == 410
        assert usage.output_tokens == 95

        req = recorded[0]
        assert req["path"] == "/chat/completions"
        assert req["headers"]["authorization"] == "Bearer ds-test-key"
        assert req["body"]["model"] == "deepseek-reasoner"
        assert "temperature" not in req["body"]

        node = GraphNode(
            id="meat-core",
            title="Core",
            layer=GraphLayer.MEAT,
            module_id="core",
            description="Core",
        )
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


def test_fallback_judge_client_switches_to_deepseek_when_claude_fails() -> None:
    class FailingClaudeBackend(AntigravityInternalJudgeClient):
        def __init__(self) -> None:
            super().__init__(ls_address="127.0.0.1:1", csrf_token="x")

        def _invoke_verdict(self, **kwargs: Any) -> tuple[Any, Any]:
            raise RuntimeError("Claude quota exhausted")

    class StaticDeepSeekBackend(DeepSeekJudgeClient):
        def __init__(self) -> None:
            super().__init__(api_key="ds-key", deepseek_model="deepseek-reasoner")

        def _invoke_verdict(self, **kwargs: Any) -> tuple[Any, Any]:
            from orchestrator.llm.gemini_client import TokenUsage
            from orchestrator.models import CriterionResult, JudgeVerdict

            return (
                JudgeVerdict(
                    verdict=VerdictType.APPROVE,
                    score=90,
                    summary="DeepSeek fallback succeeded.",
                    criteria_results=[
                        CriterionResult(id="SPEC", passed=True, evidence="Valid")
                    ],
                    verifier_engine="deepseek_api_fallback",
                    model="deepseek-reasoner",
                    attempt=kwargs.get("attempt", 1),
                ),
                TokenUsage(input_tokens=200, output_tokens=60),
            )

    fallback = FallbackJudgeClient([FailingClaudeBackend(), StaticDeepSeekBackend()])
    verdict, usage = fallback.audit_specification(
        model="ignored",
        capability_map_yaml="project_name: demo",
        specs_by_module={"core": "## Objective\nOk"},
        system_prompt="Audit",
    )
    assert verdict.verifier_engine == "deepseek_api_fallback"
    assert verdict.score == 90
    assert usage.input_tokens == 200

    node = GraphNode(
        id="meat-core",
        title="Core",
        layer=GraphLayer.MEAT,
        module_id="core",
        description="Core",
    )
    with pytest.raises(ValueError, match="Context isolation violation"):
        fallback.judge_node(
            model="ignored",
            node=node,
            spec_md="",
            zeroshot_plan_md="",
            git_diff="",
            qa_report="",
            changed_files=[],
            attempt=1,
            system_prompt="Verify",
            gemini_transcript="forbidden",
        )


def test_load_dotenv_files_loads_key_without_overwriting_env(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("TEST_DS_NEW_KEY", raising=False)
    monkeypatch.setenv("TEST_DS_EXISTING_KEY", "from-shell")
    (tmp_path / ".env").write_text(
        '# comment\nTEST_DS_NEW_KEY="from-dotenv"\nTEST_DS_EXISTING_KEY=should-not-override\n',
        encoding="utf-8",
    )
    loaded = load_dotenv_files(tmp_path)
    assert (tmp_path / ".env") in loaded
    assert os.environ["TEST_DS_NEW_KEY"] == "from-dotenv"
    assert os.environ["TEST_DS_EXISTING_KEY"] == "from-shell"
    monkeypatch.delenv("TEST_DS_NEW_KEY", raising=False)
