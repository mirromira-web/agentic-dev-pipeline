"""Tests for packaged prompt resolution, per-project overrides, and engine config."""

from __future__ import annotations

from pathlib import Path

import pytest

from orchestrator.config import load_config
from orchestrator.prompt_loader import load_prompt

BASE_PROMPTS = (
    "architect.md",
    "griller.md",
    "judge_code.md",
    "judge_roster.md",
    "judge_spec.md",
    "qa_engineer.md",
    "spec_writer.md",
    "team_composer.md",
)


@pytest.mark.parametrize("prompt_name", BASE_PROMPTS)
def test_load_prompt_resolves_packaged_defaults_without_project_prompts_dir(
    tmp_path: Path, prompt_name: str
) -> None:
    text = load_prompt(tmp_path, prompt_name)
    assert text != f"Role prompt: {prompt_name}"
    assert text != f"Prompt: {prompt_name}"
    assert len(text.strip()) > 20


def test_load_prompt_prefers_project_override(tmp_path: Path) -> None:
    override_dir = tmp_path / "prompts"
    override_dir.mkdir(parents=True)
    override_file = override_dir / "architect.md"
    override_file.write_text("# Custom Project Architect", encoding="utf-8")

    assert load_prompt(tmp_path, "architect.md") == "# Custom Project Architect"


def test_soul_prompts_include_matt_pocock_guidance(tmp_path: Path) -> None:
    griller = load_prompt(tmp_path, "griller.md").lower()
    assert "design tree" in griller
    assert "frontier" in griller

    architect = load_prompt(tmp_path, "architect.md").lower()
    assert "deep module" in architect or "deep modules" in architect
    assert "seam" in architect

    spec_writer = load_prompt(tmp_path, "spec_writer.md")
    assert "User Stories" in spec_writer
    assert "GLOSSARY.md" in spec_writer
    assert "seam" in spec_writer.lower()

    judge_spec = load_prompt(tmp_path, "judge_spec.md")
    assert "GLOSSARY.md" in judge_spec
    assert "deep module" in judge_spec.lower()


def test_load_config_parses_pipeline_section_and_defaults(tmp_path: Path) -> None:
    default_cfg = load_config(tmp_path / "missing.yaml")
    assert default_cfg.pipeline.repo == "OWNER/agentic-dev-pipeline"
    assert default_cfg.pipeline.ref == "main"
    assert default_cfg.pipeline.caller_workflow_file == "app-factory.yml"

    cfg_file = tmp_path / "pipeline.config.yaml"
    cfg_file.write_text(
        """
project_name: "demo-app"
pipeline:
  repo: "acme/agentic-dev-pipeline"
  ref: "v1.2.0"
  caller_workflow_file: "custom-factory.yml"
""".strip(),
        encoding="utf-8",
    )
    parsed = load_config(cfg_file)
    assert parsed.project_name == "demo-app"
    assert parsed.pipeline.repo == "acme/agentic-dev-pipeline"
    assert parsed.pipeline.ref == "v1.2.0"
    assert parsed.pipeline.caller_workflow_file == "custom-factory.yml"
