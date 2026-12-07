"""State persistence and synchronization to the orphan 'pipeline-state' Git branch."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

from orchestrator.models import (
    HandoffSnapshot,
    JudgeVerdict,
    PipelineEvent,
    PipelineState,
    utc_now_iso,
)


class StateStore:
    """Manages state.json, events.jsonl, handoff.json, and reviews/ artifacts."""

    def __init__(self, state_dir: Path | str) -> None:
        self.state_dir = Path(state_dir)
        self.reviews_dir = self.state_dir / "reviews"
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.reviews_dir.mkdir(parents=True, exist_ok=True)

    @property
    def state_file(self) -> Path:
        return self.state_dir / "state.json"

    @property
    def events_file(self) -> Path:
        return self.state_dir / "events.jsonl"

    @property
    def handoff_file(self) -> Path:
        return self.state_dir / "handoff.json"

    def load_state(self) -> PipelineState | None:
        """Load state.json if it exists."""
        if not self.state_file.exists():
            return None
        raw = self.state_file.read_text(encoding="utf-8")
        return PipelineState.model_validate_json(raw)

    def save_state(self, state: PipelineState) -> Path:
        """Atomically write state.json with updated timestamp."""
        state.updated_at = utc_now_iso()
        tmp = self.state_file.with_suffix(".json.tmp")
        tmp.write_text(state.model_dump_json(indent=2), encoding="utf-8")
        tmp.replace(self.state_file)
        return self.state_file

    def append_event(self, event: PipelineEvent) -> Path:
        """Append one JSON line to events.jsonl."""
        with self.events_file.open("a", encoding="utf-8") as fh:
            fh.write(event.model_dump_json() + "\n")
        return self.events_file

    def read_events(self, limit: int | None = None) -> list[PipelineEvent]:
        """Read logged events from events.jsonl."""
        if not self.events_file.exists():
            return []
        lines = [
            ln.strip()
            for ln in self.events_file.read_text(encoding="utf-8").splitlines()
            if ln.strip()
        ]
        if limit is not None:
            lines = lines[-limit:]
        return [PipelineEvent.model_validate_json(ln) for ln in lines]

    def save_handoff(self, handoff: HandoffSnapshot) -> Path:
        """Write handoff.json atomically."""
        tmp = self.handoff_file.with_suffix(".json.tmp")
        tmp.write_text(handoff.model_dump_json(indent=2), encoding="utf-8")
        tmp.replace(self.handoff_file)
        return self.handoff_file

    def load_handoff(self) -> HandoffSnapshot | None:
        """Load handoff.json if present."""
        if not self.handoff_file.exists():
            return None
        return HandoffSnapshot.model_validate_json(self.handoff_file.read_text(encoding="utf-8"))

    def clear_handoff(self) -> None:
        """Archive or remove handoff.json after a new window consumes it."""
        if self.handoff_file.exists():
            self.handoff_file.unlink()

    def save_review(self, node_id: str, attempt: int, verdict: JudgeVerdict) -> Path:
        """Persist a JudgeVerdict for a node attempt."""
        review_path = self.reviews_dir / f"{node_id}-attempt-{attempt}.json"
        review_path.write_text(verdict.model_dump_json(indent=2), encoding="utf-8")
        return review_path

    def list_reviews(self, node_id: str) -> list[JudgeVerdict]:
        """Load all saved reviews for a node sorted by attempt."""
        files = sorted(self.reviews_dir.glob(f"{node_id}-attempt-*.json"))
        return [
            JudgeVerdict.model_validate_json(p.read_text(encoding="utf-8"))
            for p in files
        ]


def _run_git(cwd: Path, args: list[str], check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=check,
    )


def sync_to_state_branch(
    repo_dir: Path | str,
    state_store: StateStore,
    state_branch: str = "pipeline-state",
    push: bool = False,
    commit_message: str = "chore(pipeline-state): update telemetry",
) -> bool:
    """Sync StateStore files into an isolated orphan branch without disturbing the active checkout.

    Returns True if a new commit was created on state_branch, False if nothing changed.
    """
    repo = Path(repo_dir).resolve()
    if not (repo / ".git").exists():
        raise RuntimeError(f"Not a git repository: {repo}")

    worktree_dir = repo / ".git" / "pipeline-state-wt"
    if worktree_dir.exists():
        _run_git(repo, ["worktree", "remove", "--force", str(worktree_dir)], check=False)
        shutil.rmtree(worktree_dir, ignore_errors=True)

    branch_exists = _run_git(
        repo, ["show-ref", "--verify", f"refs/heads/{state_branch}"], check=False
    ).returncode == 0

    try:
        if branch_exists:
            _run_git(repo, ["worktree", "add", "--detach", str(worktree_dir), state_branch])
            _run_git(worktree_dir, ["checkout", "-B", state_branch])
        else:
            _run_git(repo, ["worktree", "add", "--detach", str(worktree_dir)])
            _run_git(worktree_dir, ["checkout", "--orphan", state_branch])
            _run_git(worktree_dir, ["rm", "-rf", "--quiet", "."], check=False)
            for item in list(worktree_dir.iterdir()):
                if item.name == ".git":
                    continue
                if item.is_dir():
                    shutil.rmtree(item)
                else:
                    item.unlink()

        # Copy state files from state_store into worktree root
        for fname in ("state.json", "events.jsonl", "handoff.json"):
            src = state_store.state_dir / fname
            dst = worktree_dir / fname
            if src.exists():
                shutil.copy2(src, dst)
            elif dst.exists():
                dst.unlink()

        dst_reviews = worktree_dir / "reviews"
        dst_reviews.mkdir(parents=True, exist_ok=True)
        for review_file in state_store.reviews_dir.glob("*.json"):
            shutil.copy2(review_file, dst_reviews / review_file.name)

        # Ensure git user identity exists in repo-local config if not set globally
        if _run_git(worktree_dir, ["config", "user.name"], check=False).returncode != 0:
            _run_git(worktree_dir, ["config", "user.name", "Agentic Pipeline"])
        if _run_git(worktree_dir, ["config", "user.email"], check=False).returncode != 0:
            _run_git(worktree_dir, ["config", "user.email", "pipeline@users.noreply.github.com"])

        _run_git(worktree_dir, ["add", "-A"])
        diff_res = _run_git(worktree_dir, ["diff", "--cached", "--quiet"], check=False)
        committed = False
        if diff_res.returncode != 0:
            _run_git(worktree_dir, ["commit", "-m", commit_message])
            committed = True

        if push:
            _run_git(worktree_dir, ["push", "-u", "origin", state_branch])

        return committed
    finally:
        _run_git(repo, ["worktree", "remove", "--force", str(worktree_dir)], check=False)
        shutil.rmtree(worktree_dir, ignore_errors=True)
