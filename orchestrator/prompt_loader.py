"""Prompt loader with per-project override and packaged engine defaults."""

from __future__ import annotations

from importlib.resources import files
from pathlib import Path


def load_prompt(repo_dir: Path | str, name: str, fallback: str | None = None) -> str:
    """Resolve prompt by checking project override first, then packaged engine prompts."""
    project_override = Path(repo_dir) / "prompts" / name
    if project_override.is_file():
        return project_override.read_text(encoding="utf-8")

    try:
        packaged = files("orchestrator").joinpath("prompts", name)
        if packaged.is_file():
            return packaged.read_text(encoding="utf-8")
    except (FileNotFoundError, ModuleNotFoundError, TypeError):
        pass

    local_packaged = Path(__file__).resolve().parent / "prompts" / name
    if local_packaged.is_file():
        return local_packaged.read_text(encoding="utf-8")

    legacy_root = Path(__file__).resolve().parent.parent / "prompts" / name
    if legacy_root.is_file():
        return legacy_root.read_text(encoding="utf-8")

    return fallback if fallback is not None else f"Role prompt: {name}"
