"""Google Gemini API client with structured outputs, tool loop, and token accounting."""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass
from typing import Any, Callable, Protocol, TypeVar

from pydantic import BaseModel

from orchestrator.tools import ToolSandbox

T = TypeVar("T", bound=BaseModel)


@dataclass
class TokenUsage:
    """Token consumption reported by a single LLM call or agent loop."""

    input_tokens: int = 0
    output_tokens: int = 0

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens


@dataclass
class AgentRunResult:
    """Result of an autonomous tool-calling worker/QA loop."""

    summary: str
    tokens: TokenUsage
    steps_used: int
    tool_calls_log: list[str]
    last_test_output: str = ""


class GeminiClientProtocol(Protocol):
    """Protocol implemented by both live GeminiClient and test mocks."""

    def generate_structured(
        self,
        *,
        model: str,
        system_prompt: str,
        user_prompt: str,
        schema: type[T],
    ) -> tuple[T, TokenUsage]:
        ...

    def generate_text(
        self,
        *,
        model: str,
        system_prompt: str,
        user_prompt: str,
    ) -> tuple[str, TokenUsage]:
        ...

    def run_agent_with_tools(
        self,
        *,
        model: str,
        system_prompt: str,
        user_prompt: str,
        sandbox: ToolSandbox,
        max_steps: int = 20,
    ) -> AgentRunResult:
        ...


class GeminiClient:
    """Live Google Gemini API wrapper using google-genai SDK."""

    def __init__(self, api_key: str | None = None, max_retries: int = 3) -> None:
        self.api_key = api_key or os.environ.get("GEMINI_API_KEY")
        if not self.api_key:
            raise RuntimeError(
                "GEMINI_API_KEY is required for live Gemini calls. "
                "Set it in environment or .env."
            )
        from google import genai  # local import so unit tests run without network

        self._genai = genai
        self._client = genai.Client(api_key=self.api_key)
        self.max_retries = max_retries

    def _with_retry(self, fn: Callable[[], Any]) -> Any:
        delay = 1.5
        for attempt in range(1, self.max_retries + 1):
            try:
                return fn()
            except Exception:
                if attempt == self.max_retries:
                    raise
                time.sleep(delay)
                delay *= 2
        raise RuntimeError("Unreachable retry state")

    @staticmethod
    def _extract_usage(response: Any) -> TokenUsage:
        meta = getattr(response, "usage_metadata", None)
        if not meta:
            return TokenUsage()
        return TokenUsage(
            input_tokens=int(getattr(meta, "prompt_token_count", 0) or 0),
            output_tokens=int(getattr(meta, "candidates_token_count", 0) or 0),
        )

    def generate_structured(
        self,
        *,
        model: str,
        system_prompt: str,
        user_prompt: str,
        schema: type[T],
    ) -> tuple[T, TokenUsage]:
        """Generate a validated Pydantic model from Gemini structured JSON output."""
        types = self._genai.types
        config = types.GenerateContentConfig(
            system_instruction=system_prompt,
            response_mime_type="application/json",
            response_schema=schema,
            temperature=0.2,
        )
        response = self._with_retry(
            lambda: self._client.models.generate_content(
                model=model,
                contents=user_prompt,
                config=config,
            )
        )
        usage = self._extract_usage(response)
        raw_text = response.text or "{}"
        parsed = schema.model_validate_json(raw_text)
        return parsed, usage

    def generate_text(
        self,
        *,
        model: str,
        system_prompt: str,
        user_prompt: str,
    ) -> tuple[str, TokenUsage]:
        """Generate free-form text/Markdown from Gemini."""
        types = self._genai.types
        config = types.GenerateContentConfig(
            system_instruction=system_prompt,
            temperature=0.2,
        )
        response = self._with_retry(
            lambda: self._client.models.generate_content(
                model=model,
                contents=user_prompt,
                config=config,
            )
        )
        return (response.text or ""), self._extract_usage(response)

    def run_agent_with_tools(
        self,
        *,
        model: str,
        system_prompt: str,
        user_prompt: str,
        sandbox: ToolSandbox,
        max_steps: int = 20,
    ) -> AgentRunResult:
        """Execute a bounded tool-calling loop inside ToolSandbox."""
        types = self._genai.types

        def read_file(path: str) -> str:
            """Read a UTF-8 file relative to workspace root."""
            return sandbox.read_file(path)

        def write_file(path: str, content: str) -> str:
            """Write a UTF-8 file relative to workspace root within allowed paths."""
            return sandbox.write_file(path, content)

        def edit_file(path: str, target_text: str, replacement: str) -> str:
            """Replace target_text with replacement in a workspace file."""
            return sandbox.edit_file(path, target_text, replacement)

        def list_files(subdir: str = ".") -> str:
            """List files under a workspace directory."""
            return json.dumps(sandbox.list_files(subdir=subdir))

        def search_text(query: str, subdir: str = ".") -> str:
            """Search for query substring across workspace files."""
            return json.dumps(sandbox.search_text(query=query, subdir=subdir))

        def run_shell(command: str) -> str:
            """Run a shell build/lint/test command inside workspace root."""
            res = sandbox.run_shell(command)
            return json.dumps(res)

        tools = [read_file, write_file, edit_file, list_files, search_text, run_shell]
        tool_map = {fn.__name__: fn for fn in tools}

        config = types.GenerateContentConfig(
            system_instruction=system_prompt,
            tools=tools,
            temperature=0.15,
        )

        contents: list[Any] = [user_prompt]
        total_usage = TokenUsage()
        calls_log: list[str] = []
        last_test_output = ""
        final_summary = ""

        for step in range(1, max_steps + 1):
            response = self._with_retry(
                lambda: self._client.models.generate_content(
                    model=model,
                    contents=contents,
                    config=config,
                )
            )
            step_usage = self._extract_usage(response)
            total_usage.input_tokens += step_usage.input_tokens
            total_usage.output_tokens += step_usage.output_tokens

            candidates = getattr(response, "candidates", None) or []
            if not candidates:
                break
            model_content = candidates[0].content
            contents.append(model_content)

            fn_calls = getattr(response, "function_calls", None) or []
            if not fn_calls:
                final_summary = response.text or "Completed worker loop."
                return AgentRunResult(
                    summary=final_summary,
                    tokens=total_usage,
                    steps_used=step,
                    tool_calls_log=calls_log,
                    last_test_output=last_test_output,
                )

            response_parts: list[Any] = []
            for call in fn_calls:
                name = call.name
                args = dict(call.args or {})
                calls_log.append(f"{name}({', '.join(f'{k}={str(v)[:60]}' for k, v in args.items())})")
                try:
                    output = tool_map[name](**args)
                    if name == "run_shell":
                        last_test_output = str(output)[-4000:]
                except Exception as exc:
                    output = f"ERROR: {type(exc).__name__}: {exc}"
                response_parts.append(
                    types.Part.from_function_response(
                        name=name,
                        response={"result": output},
                    )
                )
            contents.append(types.Content(role="user", parts=response_parts))

        return AgentRunResult(
            summary=final_summary or f"Reached max_steps={max_steps}",
            tokens=total_usage,
            steps_used=max_steps,
            tool_calls_log=calls_log,
            last_test_output=last_test_output,
        )
