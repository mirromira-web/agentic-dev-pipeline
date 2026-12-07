"""Restricted workspace tool sandbox for ephemeral Minnow agents."""

from __future__ import annotations

import fnmatch
import os
import subprocess
from pathlib import Path


class SandboxViolationError(PermissionError):
    """Raised when an agent attempts to read/write outside its allowed boundary."""


DEFAULT_PROTECTED_PATHS: tuple[str, ...] = (
    ".github/workflows",
    ".git",
    ".env",
    "pipeline.config.yaml",
    "specs/CAPABILITY_MAP.yaml",
    "graph/PROJECT_GRAPH.yaml",
)

DANGEROUS_SHELL_PATTERNS: tuple[str, ...] = (
    "rm -rf /",
    "format ",
    "mkfs",
    "git push --force",
    "git reset --hard origin",
)


class ToolSandbox:
    """Bounded file & shell execution sandbox enforcing module boundaries."""

    def __init__(
        self,
        root_dir: Path | str,
        allowed_paths: list[str] | None = None,
        protected_paths: tuple[str, ...] = DEFAULT_PROTECTED_PATHS,
    ) -> None:
        self.root_dir = Path(root_dir).resolve()
        self.allowed_paths = allowed_paths or ["**/*"]
        self.protected_paths = protected_paths

    def _resolve_safe(self, rel_path: str, for_write: bool = False) -> Path:
        candidate = (self.root_dir / rel_path).resolve()
        try:
            rel = candidate.relative_to(self.root_dir).as_posix()
        except ValueError as exc:
            raise SandboxViolationError(
                f"Path traversal denied outside workspace: '{rel_path}'"
            ) from exc

        for prot in self.protected_paths:
            prot_norm = prot.strip("/")
            if rel == prot_norm or rel.startswith(f"{prot_norm}/"):
                raise SandboxViolationError(
                    f"Access to protected path denied: '{rel}'"
                )

        if for_write and self.allowed_paths:
            if not any(
                fnmatch.fnmatch(rel, pat) or fnmatch.fnmatch(rel, pat.rstrip("/") + "/**")
                for pat in self.allowed_paths
            ):
                raise SandboxViolationError(
                    f"Write to '{rel}' denied; allowed_paths={self.allowed_paths}"
                )
        return candidate

    def read_file(self, path: str, max_chars: int = 40000) -> str:
        """Read a UTF-8 file inside the workspace."""
        target = self._resolve_safe(path, for_write=False)
        if not target.exists():
            raise FileNotFoundError(f"File not found: {path}")
        text = target.read_text(encoding="utf-8", errors="replace")
        if len(text) > max_chars:
            return text[:max_chars] + f"\n... [truncated {len(text) - max_chars} chars]"
        return text

    def write_file(self, path: str, content: str) -> str:
        """Create or overwrite a file inside allowed_paths."""
        target = self._resolve_safe(path, for_write=True)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        return f"Wrote {len(content)} chars to {path}"

    def edit_file(self, path: str, target_text: str, replacement: str) -> str:
        """Replace an exact snippet inside an allowed file."""
        target = self._resolve_safe(path, for_write=True)
        if not target.exists():
            raise FileNotFoundError(f"File not found: {path}")
        current = target.read_text(encoding="utf-8")
        if target_text not in current:
            raise ValueError(f"Target snippet not found in {path}")
        updated = current.replace(target_text, replacement, 1)
        target.write_text(updated, encoding="utf-8")
        return f"Updated {path}"

    def list_files(self, subdir: str = ".", limit: int = 200) -> list[str]:
        """List non-ignored files in the workspace."""
        base = self._resolve_safe(subdir, for_write=False)
        if not base.exists():
            return []
        results: list[str] = []
        skip_dirs = {".git", ".venv", "node_modules", "__pycache__", "dist"}
        for root, dirs, files in os.walk(base):
            dirs[:] = [d for d in sorted(dirs) if d not in skip_dirs]
            for name in sorted(files):
                rel = (Path(root) / name).resolve().relative_to(self.root_dir).as_posix()
                results.append(rel)
                if len(results) >= limit:
                    return results
        return results

    def search_text(self, query: str, subdir: str = ".", limit: int = 50) -> list[str]:
        """Search for substring occurrences across workspace files."""
        matches: list[str] = []
        for rel in self.list_files(subdir=subdir, limit=500):
            try:
                content = (self.root_dir / rel).read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            for idx, line in enumerate(content.splitlines(), start=1):
                if query in line:
                    matches.append(f"{rel}:{idx}: {line.strip()[:160]}")
                    if len(matches) >= limit:
                        return matches
        return matches

    def run_shell(self, command: str, timeout: int = 120) -> dict[str, object]:
        """Execute a build/lint/test command inside workspace root with timeout."""
        lowered = command.lower()
        for bad in DANGEROUS_SHELL_PATTERNS:
            if bad in lowered:
                raise SandboxViolationError(f"Blocked dangerous command pattern: '{bad}'")
        proc = subprocess.run(
            command,
            cwd=str(self.root_dir),
            shell=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
        return {
            "returncode": proc.returncode,
            "stdout": proc.stdout[-12000:],
            "stderr": proc.stderr[-12000:],
        }
