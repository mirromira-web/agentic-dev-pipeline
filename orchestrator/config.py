"""Configuration loader for pipeline.config.yaml."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field, model_validator


class ModelsConfig(BaseModel):
    """Model identifiers assigned to fixed and default roles."""

    architect: str = "gemini-2.5-pro"
    spec_writer: str = "gemini-2.5-pro"
    team_composer: str = "gemini-2.5-pro"
    default_worker: str = "gemini-2.5-pro"
    default_qa: str = "gemini-2.5-flash"
    judge: str = "claude-sonnet-4-5"


class TeamLimitsConfig(BaseModel):
    """Hard caps on dynamic team size and concurrency."""

    max_total_agents: int = Field(default=8, ge=1)
    max_parallel_workers: int = Field(default=3, ge=1)


class OrchestratorContextConfig(BaseModel):
    """400k Context Window Guard thresholds for Elephant Drain & Rollover."""

    soft_drain_tokens: int = Field(default=300000, ge=1000)
    hard_cap_tokens: int = Field(default=400000, ge=1000)
    max_receipt_chars: int = Field(default=2048, ge=256)

    @model_validator(mode="after")
    def _validate_thresholds(self) -> "OrchestratorContextConfig":
        if self.soft_drain_tokens > self.hard_cap_tokens:
            raise ValueError("soft_drain_tokens must be <= hard_cap_tokens")
        return self


class ExecutionConfig(BaseModel):
    """Execution retry, timing, and Git delivery settings."""

    max_retries: int = Field(default=3, ge=1)
    max_job_minutes: int = Field(default=25, ge=1)
    auto_merge_on_approve: bool = True
    state_branch: str = "pipeline-state"
    worker_max_steps: int = Field(default=20, ge=1)


class VerificationConfig(BaseModel):
    """Zeroshot / Claude verification settings."""

    verifier_mode: Literal["zeroshot_cli", "zeroshot_platform", "claude_direct"] = "zeroshot_cli"
    fallback_to_claude_direct: bool = True
    min_approve_score: int = Field(default=80, ge=0, le=100)
    judge_backend: Literal[
        "antigravity_internal", "agy_cli", "anthropic_api", "deepseek_api", "auto"
    ] = "antigravity_internal"
    antigravity_judge_model: str = "Claude Sonnet 5.5 (thinking)"
    fallback_to_anthropic_api: bool = True
    fallback_to_deepseek_api: bool = True
    deepseek_judge_model: str = "deepseek-reasoner"
    deepseek_base_url: str = "https://api.deepseek.com"
    antigravity_timeout_seconds: int = Field(default=300, ge=10, le=1800)


class PipelineEngineConfig(BaseModel):
    """Reference to the central reusable App Factory engine repository."""

    repo: str = "OWNER/agentic-dev-pipeline"
    ref: str = "main"
    caller_workflow_file: str = "app-factory.yml"


class PipelineConfig(BaseModel):
    """Root configuration schema parsed from pipeline.config.yaml."""

    project_name: str = "agentic-dev-pipeline"
    base_branch: str = "main"
    pipeline: PipelineEngineConfig = Field(default_factory=PipelineEngineConfig)
    models: ModelsConfig = Field(default_factory=ModelsConfig)
    team_limits: TeamLimitsConfig = Field(default_factory=TeamLimitsConfig)
    orchestrator_context: OrchestratorContextConfig = Field(default_factory=OrchestratorContextConfig)
    execution: ExecutionConfig = Field(default_factory=ExecutionConfig)
    verification: VerificationConfig = Field(default_factory=VerificationConfig)


def load_dotenv_files(repo_dir: Path | str | None = None) -> list[Path]:
    """Load .env files from target repo and engine root without overwriting existing env vars."""
    candidates: list[Path] = []
    if repo_dir is not None:
        candidates.append(Path(repo_dir) / ".env")
    engine_env = Path(__file__).resolve().parent.parent / ".env"
    if engine_env not in candidates:
        candidates.append(engine_env)

    loaded: list[Path] = []
    for env_path in candidates:
        if not env_path.is_file():
            continue
        for raw_line in env_path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("export "):
                line = line[7:].strip()
            if "=" not in line:
                continue
            key, val = line.split("=", 1)
            key = key.strip()
            val = val.strip()
            if not key:
                continue
            if len(val) >= 2 and (
                (val[0] == val[-1] == '"') or (val[0] == val[-1] == "'")
            ):
                val = val[1:-1]
            os.environ.setdefault(key, val)
        loaded.append(env_path)
    return loaded


def load_config(config_path: Path | str | None = None) -> PipelineConfig:
    """Load pipeline.config.yaml from disk or return defaults if absent."""
    path = Path(config_path) if config_path else Path.cwd() / "pipeline.config.yaml"
    if not path.exists():
        return PipelineConfig()
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return PipelineConfig.model_validate(data)
