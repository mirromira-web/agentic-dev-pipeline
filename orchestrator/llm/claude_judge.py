"""Strictly isolated Claude Judge clients (Antigravity internal quota, agy CLI, or Anthropic API)."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from orchestrator.llm.gemini_client import TokenUsage
from orchestrator.models import GraphNode, JudgeVerdict, TeamRoster, VerdictType

if TYPE_CHECKING:
    from orchestrator.config import PipelineConfig

FORBIDDEN_CONTEXT_KEYS = frozenset(
    {
        "worker_history",
        "worker_thoughts",
        "gemini_transcript",
        "conversation_history",
        "internal_reasoning",
    }
)


def assert_isolated_context(payload: dict[str, Any]) -> None:
    """Guard ensuring Gemini worker thoughts/history never leak into Claude Judge."""
    bad = FORBIDDEN_CONTEXT_KEYS.intersection(payload.keys())
    if bad:
        raise ValueError(
            f"Context isolation violation: Judge cannot receive keys {sorted(bad)}"
        )


def _verdict_tool_schema() -> dict[str, Any]:
    return {
        "name": "submit_judge_verdict",
        "description": "Submit the final structured verification verdict.",
        "input_schema": {
            "type": "object",
            "properties": {
                "verdict": {
                    "type": "string",
                    "enum": ["APPROVE", "CHANGES_REQUESTED", "ESCALATE"],
                },
                "score": {"type": "integer", "minimum": 0, "maximum": 100},
                "summary": {"type": "string"},
                "criteria_results": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "id": {"type": "string"},
                            "passed": {"type": "boolean"},
                            "evidence": {"type": "string"},
                        },
                        "required": ["id", "passed", "evidence"],
                    },
                },
                "blocking_issues": {"type": "array", "items": {"type": "string"}},
                "suggestions": {"type": "array", "items": {"type": "string"}},
            },
            "required": [
                "verdict",
                "score",
                "summary",
                "criteria_results",
                "blocking_issues",
                "suggestions",
            ],
        },
    }


def _extract_json_object(raw_text: str) -> dict[str, Any]:
    """Parse a JSON object from raw text or a markdown ```json fenced block."""
    text = raw_text.strip()
    fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, flags=re.DOTALL)
    if fence:
        text = fence.group(1).strip()
    else:
        start = text.find("{")
        end = text.rfind("}")
        if start != -1 and end > start:
            text = text[start : end + 1]
    parsed = json.loads(text)
    if not isinstance(parsed, dict):
        raise ValueError("Expected JSON object for JudgeVerdict")
    return parsed


class ClaudeJudgeProtocol(Protocol):
    """Protocol for independent cross-provider verification."""

    def audit_specification(
        self,
        *,
        model: str,
        capability_map_yaml: str,
        specs_by_module: dict[str, str],
        system_prompt: str,
        soul_context: str = "",
    ) -> tuple[JudgeVerdict, TokenUsage]:
        ...

    def audit_team_roster(
        self,
        *,
        model: str,
        graph_yaml: str,
        roster: TeamRoster,
        max_total_agents: int,
        max_parallel_workers: int,
        system_prompt: str,
    ) -> tuple[JudgeVerdict, TokenUsage]:
        ...

    def judge_node(
        self,
        *,
        model: str,
        node: GraphNode,
        spec_md: str,
        zeroshot_plan_md: str,
        git_diff: str,
        qa_report: str,
        changed_files: list[str],
        attempt: int,
        system_prompt: str,
        **extra_forbidden_check: Any,
    ) -> tuple[JudgeVerdict, TokenUsage]:
        ...


class _BaseClaudeJudge:
    """Shared isolated prompt construction and verdict guards for all Claude Judge backends."""

    def _invoke_verdict(
        self,
        *,
        model: str,
        system_prompt: str,
        user_prompt: str,
        attempt: int = 1,
        verifier_engine: str = "claude_direct",
    ) -> tuple[JudgeVerdict, TokenUsage]:
        raise NotImplementedError

    def audit_specification(
        self,
        *,
        model: str,
        capability_map_yaml: str,
        specs_by_module: dict[str, str],
        system_prompt: str,
        soul_context: str = "",
    ) -> tuple[JudgeVerdict, TokenUsage]:
        """Audit Soul phase capability map & module specs before user approval."""
        specs_blob = "\n\n".join(
            f"### SPEC: {mod}\n{content}" for mod, content in specs_by_module.items()
        )
        soul_section = ""
        if soul_context.strip():
            soul_section = (
                "\n\n## Domain & Grilling Context (Glossary, ADRs, PRD / Grill Notes)\n"
                f"{soul_context.strip()}"
            )
        prompt = (
            "Audit the following CAPABILITY_MAP.yaml and module specifications for "
            "completeness, acyclic dependencies, deep-module interfaces/seams, "
            "glossary/ADR alignment, clear boundaries, and testable criteria.\n\n"
            f"```yaml\n{capability_map_yaml}\n```\n\n{specs_blob}{soul_section}"
        )
        return self._invoke_verdict(
            model=model,
            system_prompt=system_prompt,
            user_prompt=prompt,
            attempt=1,
            verifier_engine="claude_spec_auditor",
        )

    def audit_team_roster(
        self,
        *,
        model: str,
        graph_yaml: str,
        roster: TeamRoster,
        max_total_agents: int,
        max_parallel_workers: int,
        system_prompt: str,
    ) -> tuple[JudgeVerdict, TokenUsage]:
        """Audit Bones phase dynamic roster against rigid PROJECT_GRAPH and limits."""
        prompt = (
            f"Audit the generated TEAM_ROSTER against PROJECT_GRAPH.yaml.\n"
            f"Limits: max_total_agents={max_total_agents}, max_parallel_workers={max_parallel_workers}.\n"
            f"Verify every node is covered and the Judge stays isolated on Anthropic.\n\n"
            f"### PROJECT_GRAPH.yaml\n```yaml\n{graph_yaml}\n```\n\n"
            f"### TEAM_ROSTER\n```json\n{roster.model_dump_json(indent=2)}\n```"
        )
        return self._invoke_verdict(
            model=model,
            system_prompt=system_prompt,
            user_prompt=prompt,
            attempt=1,
            verifier_engine="claude_roster_auditor",
        )

    def judge_node(
        self,
        *,
        model: str,
        node: GraphNode,
        spec_md: str,
        zeroshot_plan_md: str,
        git_diff: str,
        qa_report: str,
        changed_files: list[str],
        attempt: int,
        system_prompt: str,
        **extra_forbidden_check: Any,
    ) -> tuple[JudgeVerdict, TokenUsage]:
        """Verify an implemented graph node in complete isolation from worker thoughts."""
        assert_isolated_context(extra_forbidden_check)
        if extra_forbidden_check:
            raise ValueError(
                f"Unexpected extra fields passed to isolated Judge: {sorted(extra_forbidden_check)}"
            )

        criteria_json = json.dumps(
            [c.model_dump() for c in node.acceptance_criteria], indent=2
        )
        prompt = (
            f"Verify GraphNode `{node.id}` (module `{node.module_id}`, attempt #{attempt}).\n\n"
            f"## Task Description\n{node.description}\n\n"
            f"## Acceptance Criteria\n```json\n{criteria_json}\n```\n\n"
            f"## Zeroshot Plan (.zeroshot/plans/{node.id}.md)\n{zeroshot_plan_md}\n\n"
            f"## Module Spec (SPEC-{node.module_id}.md)\n{spec_md[:16000]}\n\n"
            f"## Changed Files\n{json.dumps(changed_files, indent=2)}\n\n"
            f"## Real QA Test & Lint Report\n```\n{qa_report[:12000]}\n```\n\n"
            f"## Real Git Diff\n```diff\n{git_diff[:28000]}\n```"
        )
        verdict, usage = self._invoke_verdict(
            model=model,
            system_prompt=system_prompt,
            user_prompt=prompt,
            attempt=attempt,
            verifier_engine="claude_direct",
        )
        if verdict.verdict == VerdictType.APPROVE and any(not c.passed for c in verdict.criteria_results):
            verdict = verdict.model_copy(
                update={
                    "verdict": VerdictType.CHANGES_REQUESTED,
                    "blocking_issues": verdict.blocking_issues
                    + ["One or more AC-* criteria did not pass verification."],
                }
            )
        return verdict, usage


class ClaudeJudgeClient(_BaseClaudeJudge):
    """Live Anthropic Claude API judge enforcing structured verdicts and isolated context."""

    def __init__(self, api_key: str | None = None, max_retries: int = 3) -> None:
        self.api_key = api_key or os.environ.get("ANTHROPIC_API_KEY")
        if not self.api_key:
            raise RuntimeError(
                "ANTHROPIC_API_KEY is required for Claude Judge. "
                "Set it in environment or .env."
            )
        import anthropic  # local import so offline unit tests stay dependency-light

        self._client = anthropic.Anthropic(api_key=self.api_key)
        self.max_retries = max_retries

    @staticmethod
    def _verdict_tool_schema() -> dict[str, Any]:
        return _verdict_tool_schema()

    def _invoke_verdict(
        self,
        *,
        model: str,
        system_prompt: str,
        user_prompt: str,
        attempt: int = 1,
        verifier_engine: str = "claude_direct",
    ) -> tuple[JudgeVerdict, TokenUsage]:
        delay = 1.5
        last_exc: Exception | None = None
        for idx in range(self.max_retries):
            try:
                msg = self._client.messages.create(
                    model=model,
                    max_tokens=2048,
                    temperature=0.0,
                    system=system_prompt,
                    tools=[_verdict_tool_schema()],
                    tool_choice={"type": "tool", "name": "submit_judge_verdict"},
                    messages=[{"role": "user", "content": user_prompt}],
                )
                usage = TokenUsage(
                    input_tokens=int(getattr(msg.usage, "input_tokens", 0) or 0),
                    output_tokens=int(getattr(msg.usage, "output_tokens", 0) or 0),
                )
                for block in msg.content:
                    if getattr(block, "type", None) == "tool_use" and block.name == "submit_judge_verdict":
                        data = dict(block.input)
                        data["verifier_engine"] = verifier_engine
                        data["model"] = model
                        data["attempt"] = attempt
                        return JudgeVerdict.model_validate(data), usage
                raise RuntimeError("Claude response did not invoke submit_judge_verdict tool")
            except Exception as exc:
                last_exc = exc
                if idx + 1 == self.max_retries:
                    raise
                time.sleep(delay)
                delay *= 2
        raise RuntimeError(f"Claude Judge failed: {last_exc}")


class AntigravityInternalJudgeClient(_BaseClaudeJudge):
    """Isolated Claude Judge running on Antigravity's internal ConversationService quota."""

    def __init__(
        self,
        *,
        ls_address: str | None = None,
        csrf_token: str | None = None,
        project_id: str | None = None,
        antigravity_model: str = "Claude Sonnet 5.5 (thinking)",
        repo_dir: Path | str | None = None,
        timeout_seconds: int = 300,
        poll_interval_seconds: float = 2.0,
    ) -> None:
        self.ls_address = (ls_address or os.environ.get("ANTIGRAVITY_LS_ADDRESS", "")).strip()
        self.csrf_token = (csrf_token or os.environ.get("ANTIGRAVITY_CSRF_TOKEN", "")).strip()
        self.project_id = (project_id if project_id is not None else os.environ.get("ANTIGRAVITY_PROJECT_ID", "")).strip()
        if not self.ls_address or not self.csrf_token:
            raise RuntimeError(
                "ANTIGRAVITY_LS_ADDRESS and ANTIGRAVITY_CSRF_TOKEN are required for AntigravityInternalJudgeClient."
            )
        self.antigravity_model = antigravity_model
        self.repo_dir = Path(repo_dir) if repo_dir else None
        self.timeout_seconds = timeout_seconds
        self.poll_interval_seconds = poll_interval_seconds

    def _call_service(self, method: str, payload: dict[str, Any]) -> dict[str, Any]:
        url = f"http://{self.ls_address}/product.v1.ConversationService/{method}"
        body = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=body,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "Connect-Protocol-Version": "1",
                "x-antigravity-csrf-token": self.csrf_token,
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                raw = resp.read().decode("utf-8")
                return json.loads(raw) if raw.strip() else {}
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(
                f"Antigravity ConversationService/{method} failed with HTTP {exc.code}: {detail}"
            ) from exc

    def _make_verdict_path(self) -> Path:
        if self.repo_dir is not None:
            reviews_dir = self.repo_dir / ".pipeline-state" / "reviews"
            reviews_dir.mkdir(parents=True, exist_ok=True)
            return (reviews_dir / f".ag-judge-{uuid.uuid4().hex}.json").resolve()
        return Path(tempfile.gettempdir()) / f"ag-judge-{uuid.uuid4().hex}.json"

    def _invoke_verdict(
        self,
        *,
        model: str,
        system_prompt: str,
        user_prompt: str,
        attempt: int = 1,
        verifier_engine: str = "claude_direct",
    ) -> tuple[JudgeVerdict, TokenUsage]:
        verdict_file = self._make_verdict_path()
        schema_json = json.dumps(_verdict_tool_schema()["input_schema"], indent=2)
        isolated_prompt = (
            f"{system_prompt}\n\n"
            "## Isolation & Output Contract\n"
            "- You are running as a strictly isolated Judge with ZERO prior conversation context.\n"
            f"- Write ONLY a valid JSON object matching the schema below to `{verdict_file.as_posix()}`.\n"
            "- Do NOT edit project source code or specs. After writing the JSON file, stop immediately.\n\n"
            f"### Required JSON Schema\n```json\n{schema_json}\n```\n\n"
            f"### Review Payload\n{user_prompt}"
        )

        create_payload: dict[str, Any] = {
            "title": f"App Factory Isolated Claude Judge ({verifier_engine})",
            "model": self.antigravity_model,
            "tags": ["app-factory", "claude-judge", "isolated"],
            "prompt": [{"text": isolated_prompt}],
        }
        if self.project_id:
            create_payload["projectId"] = self.project_id

        conv_id: str | None = None
        try:
            created = self._call_service("CreateConversation", create_payload)
            conv_obj = created.get("conversation", created)
            conv_id = str(conv_obj.get("id", "")).strip()
            if not conv_id:
                raise RuntimeError(f"ConversationService/CreateConversation returned no id: {created}")

            deadline = time.monotonic() + self.timeout_seconds
            while True:
                conv_state = self._call_service("GetConversation", {"conversationId": conv_id})
                inner = conv_state.get("conversation", conv_state)
                run_state = inner.get("state", {}).get("runState", "")
                if run_state == "RUN_STATE_IDLE" and verdict_file.is_file():
                    break
                if run_state == "RUN_STATE_IDLE" and not verdict_file.is_file():
                    raise RuntimeError(
                        f"Isolated Antigravity Judge finished ({conv_id}) without writing verdict file {verdict_file}"
                    )
                if time.monotonic() >= deadline:
                    raise TimeoutError(
                        f"Timed out waiting {self.timeout_seconds}s for Antigravity Judge conversation {conv_id}"
                    )
                time.sleep(self.poll_interval_seconds)

            data = _extract_json_object(verdict_file.read_text(encoding="utf-8"))
            data["verifier_engine"] = "antigravity_internal_claude"
            data["model"] = self.antigravity_model
            data["attempt"] = attempt
            return JudgeVerdict.model_validate(data), TokenUsage()
        finally:
            if conv_id:
                try:
                    self._call_service(
                        "UpdateConversation",
                        {"conversationId": conv_id, "annotations": {"archived": True}},
                    )
                except Exception:
                    pass
            if verdict_file.exists():
                try:
                    verdict_file.unlink()
                except OSError:
                    pass


class AgyCliJudgeClient(_BaseClaudeJudge):
    """Isolated Claude Judge running via `agy -p` headless CLI using Antigravity plan quota."""

    def __init__(
        self,
        *,
        antigravity_model: str = "Claude Sonnet 5.5 (thinking)",
        agy_executable: str | None = None,
        timeout_seconds: int = 300,
    ) -> None:
        self.antigravity_model = antigravity_model
        self.agy_executable = agy_executable or shutil.which("agy") or "agy"
        self.timeout_seconds = timeout_seconds

    def _invoke_verdict(
        self,
        *,
        model: str,
        system_prompt: str,
        user_prompt: str,
        attempt: int = 1,
        verifier_engine: str = "claude_direct",
    ) -> tuple[JudgeVerdict, TokenUsage]:
        schema_str = json.dumps(_verdict_tool_schema()["input_schema"])
        full_prompt = f"{system_prompt}\n\n{user_prompt}"
        cmd = [
            self.agy_executable,
            "-p",
            full_prompt,
            "--model",
            self.antigravity_model,
            "--output-format",
            "json",
            "--json-schema",
            schema_str,
        ]
        res = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=self.timeout_seconds,
        )
        if res.returncode != 0:
            raise RuntimeError(
                f"agy CLI Judge exited with code {res.returncode}: {res.stderr.strip() or res.stdout.strip()}"
            )

        envelope = _extract_json_object(res.stdout)
        structured = envelope.get("structured_output")
        if isinstance(structured, dict):
            data = dict(structured)
        elif isinstance(envelope.get("response"), str):
            data = _extract_json_object(envelope["response"])
        else:
            data = dict(envelope)

        data["verifier_engine"] = "agy_cli_claude"
        data["model"] = self.antigravity_model
        data["attempt"] = attempt
        usage_raw = envelope.get("usage") or {}
        usage = TokenUsage(
            input_tokens=int(usage_raw.get("input_tokens", 0) or 0),
            output_tokens=int(usage_raw.get("output_tokens", 0) or 0),
        )
        return JudgeVerdict.model_validate(data), usage


class DeepSeekJudgeClient(_BaseClaudeJudge):
    """Isolated DeepSeek API Judge (e.g. deepseek-reasoner) used when Claude is unavailable."""

    def __init__(
        self,
        *,
        api_key: str | None = None,
        deepseek_model: str = "deepseek-reasoner",
        base_url: str | None = None,
        timeout_seconds: int = 180,
        max_retries: int = 3,
    ) -> None:
        self.api_key = (api_key or os.environ.get("DEEPSEEK_API_KEY", "")).strip()
        if not self.api_key:
            raise RuntimeError(
                "DEEPSEEK_API_KEY is required for DeepSeekJudgeClient. "
                "Set it in .env, environment, or GitHub Actions secrets."
            )
        self.deepseek_model = deepseek_model
        raw_base = (base_url or os.environ.get("DEEPSEEK_BASE_URL") or "https://api.deepseek.com").strip()
        self.base_url = raw_base.rstrip("/")
        self.timeout_seconds = timeout_seconds
        self.max_retries = max_retries

    def _invoke_verdict(
        self,
        *,
        model: str,
        system_prompt: str,
        user_prompt: str,
        attempt: int = 1,
        verifier_engine: str = "claude_direct",
    ) -> tuple[JudgeVerdict, TokenUsage]:
        schema_json = json.dumps(_verdict_tool_schema()["input_schema"], indent=2)
        full_system = (
            f"{system_prompt}\n\n"
            "## Output Format\n"
            "Respond with ONLY a valid JSON object matching this exact schema "
            "(no extra prose before or after):\n"
            f"```json\n{schema_json}\n```"
        )
        payload: dict[str, Any] = {
            "model": self.deepseek_model,
            "messages": [
                {"role": "system", "content": full_system},
                {"role": "user", "content": user_prompt},
            ],
            "stream": False,
        }
        if "reasoner" not in self.deepseek_model.lower():
            payload["temperature"] = 0.0

        url = f"{self.base_url}/chat/completions"
        delay = 1.5
        last_exc: Exception | None = None
        for idx in range(self.max_retries):
            try:
                req = urllib.request.Request(
                    url,
                    data=json.dumps(payload).encode("utf-8"),
                    method="POST",
                    headers={
                        "Content-Type": "application/json",
                        "Authorization": f"Bearer {self.api_key}",
                    },
                )
                with urllib.request.urlopen(req, timeout=self.timeout_seconds) as resp:
                    raw = resp.read().decode("utf-8")
                body = json.loads(raw)
                choices = body.get("choices") or []
                if not choices:
                    raise RuntimeError(f"DeepSeek response contained no choices: {body}")
                content = str(choices[0].get("message", {}).get("content", ""))
                data = _extract_json_object(content)
                data["verifier_engine"] = "deepseek_api_fallback"
                data["model"] = self.deepseek_model
                data["attempt"] = attempt
                usage_raw = body.get("usage") or {}
                usage = TokenUsage(
                    input_tokens=int(usage_raw.get("prompt_tokens", 0) or 0),
                    output_tokens=int(usage_raw.get("completion_tokens", 0) or 0),
                )
                return JudgeVerdict.model_validate(data), usage
            except urllib.error.HTTPError as exc:
                detail = exc.read().decode("utf-8", errors="replace")
                last_exc = RuntimeError(f"DeepSeek API HTTP {exc.code}: {detail}")
                if idx + 1 == self.max_retries:
                    raise last_exc from exc
            except Exception as exc:
                last_exc = exc
                if idx + 1 == self.max_retries:
                    raise
            time.sleep(delay)
            delay *= 2
        raise RuntimeError(f"DeepSeek Judge failed: {last_exc}")


class FallbackJudgeClient(_BaseClaudeJudge):
    """Tries ordered isolated Judge backends (e.g. Claude -> Anthropic API -> DeepSeek)."""

    def __init__(self, backends: list[_BaseClaudeJudge]) -> None:
        if not backends:
            raise ValueError("FallbackJudgeClient requires at least one backend")
        self.backends = list(backends)

    def _invoke_verdict(
        self,
        *,
        model: str,
        system_prompt: str,
        user_prompt: str,
        attempt: int = 1,
        verifier_engine: str = "claude_direct",
    ) -> tuple[JudgeVerdict, TokenUsage]:
        errors: list[str] = []
        for backend in self.backends:
            try:
                return backend._invoke_verdict(
                    model=model,
                    system_prompt=system_prompt,
                    user_prompt=user_prompt,
                    attempt=attempt,
                    verifier_engine=verifier_engine,
                )
            except Exception as exc:
                errors.append(f"{type(backend).__name__}: {exc}")
        raise RuntimeError("All Judge backends failed: " + " | ".join(errors))


def _make_deepseek_client(config: PipelineConfig) -> DeepSeekJudgeClient:
    ver_cfg = config.verification
    return DeepSeekJudgeClient(
        deepseek_model=ver_cfg.deepseek_judge_model,
        base_url=ver_cfg.deepseek_base_url,
    )


def create_judge_client(
    config: PipelineConfig,
    repo_dir: Path | str | None = None,
    *,
    load_dotenv: bool = True,
) -> ClaudeJudgeProtocol:
    """Select ordered isolated Judge backends (Antigravity Claude -> Anthropic API -> DeepSeek)."""
    if load_dotenv:
        from orchestrator.config import load_dotenv_files

        load_dotenv_files(repo_dir)

    ver_cfg = config.verification
    backend = ver_cfg.judge_backend

    if backend == "deepseek_api":
        return _make_deepseek_client(config)

    if backend == "agy_cli":
        backends: list[_BaseClaudeJudge] = [
            AgyCliJudgeClient(
                antigravity_model=ver_cfg.antigravity_judge_model,
                timeout_seconds=ver_cfg.antigravity_timeout_seconds,
            )
        ]
        if ver_cfg.fallback_to_deepseek_api and os.environ.get("DEEPSEEK_API_KEY"):
            backends.append(_make_deepseek_client(config))
        return backends[0] if len(backends) == 1 else FallbackJudgeClient(backends)

    if backend == "anthropic_api":
        backends = []
        if os.environ.get("ANTHROPIC_API_KEY"):
            backends.append(ClaudeJudgeClient())
        if ver_cfg.fallback_to_deepseek_api and os.environ.get("DEEPSEEK_API_KEY"):
            backends.append(_make_deepseek_client(config))
        if not backends:
            return ClaudeJudgeClient()
        return backends[0] if len(backends) == 1 else FallbackJudgeClient(backends)

    if backend in {"antigravity_internal", "auto"}:
        backends = []
        if shutil.which("agy"):
            backends.append(
                AgyCliJudgeClient(
                    antigravity_model=ver_cfg.antigravity_judge_model,
                    timeout_seconds=ver_cfg.antigravity_timeout_seconds,
                )
            )
        elif os.environ.get("ANTIGRAVITY_LS_ADDRESS") and os.environ.get("ANTIGRAVITY_CSRF_TOKEN"):
            backends.append(
                AntigravityInternalJudgeClient(
                    antigravity_model=ver_cfg.antigravity_judge_model,
                    repo_dir=repo_dir,
                    timeout_seconds=ver_cfg.antigravity_timeout_seconds,
                )
            )
        if ver_cfg.fallback_to_anthropic_api and os.environ.get("ANTHROPIC_API_KEY"):
            backends.append(ClaudeJudgeClient())
        if ver_cfg.fallback_to_deepseek_api and os.environ.get("DEEPSEEK_API_KEY"):
            backends.append(_make_deepseek_client(config))

        if not backends:
            raise RuntimeError(
                "No Judge backend available. Run inside Antigravity (internal quota), "
                "install `agy` CLI, or set ANTHROPIC_API_KEY / DEEPSEEK_API_KEY."
            )
        return backends[0] if len(backends) == 1 else FallbackJudgeClient(backends)

    raise ValueError(f"Unsupported judge_backend: {backend}")
