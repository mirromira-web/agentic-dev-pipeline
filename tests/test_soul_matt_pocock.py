"""Tests for Matt Pocock Soul phase integration (grilling, glossary/ADR/PRD ingestion, template)."""

from __future__ import annotations

from pathlib import Path
from typing import Any, TypeVar

import pytest
import yaml
from pydantic import BaseModel

from orchestrator.agents.spec_pipeline import (
    approve_spec,
    collect_soul_context,
    format_soul_context,
    run_grill_round,
    run_soul_final_claude_audit,
    run_spec_phase,
)
from orchestrator.config import PipelineConfig
from orchestrator.dag import validate_spec_markdown
from orchestrator.llm.gemini_client import AgentRunResult, TokenUsage
from orchestrator.models import (
    CapabilityMap,
    CapabilityModule,
    CriterionResult,
    JudgeVerdict,
    NodeStatus,
    VerdictType,
)
from orchestrator.state_store import StateStore
from orchestrator.tools import ToolSandbox

T = TypeVar("T", bound=BaseModel)


class CapturingGeminiClient:
    """Mock Gemini client recording prompts across griller, architect, and spec_writer."""

    def __init__(self) -> None:
        self.structured_prompts: list[str] = []
        self.text_calls: list[dict[str, str]] = []

    def generate_structured(
        self,
        *,
        model: str,
        system_prompt: str,
        user_prompt: str,
        schema: type[T],
    ) -> tuple[T, TokenUsage]:
        self.structured_prompts.append(user_prompt)
        obj = CapabilityMap(
            project_name="ledger-app",
            objective="Double-entry ledger.",
            tech_stack=["Python 3.11"],
            modules=[
                CapabilityModule(
                    module_id="ledger-core",
                    title="Ledger Core",
                    responsibility="Post balanced entries across a single seam.",
                    depends_on=[],
                    contracts=["post_entry(entry) -> Receipt"],
                    verify_cmd="pytest -q",
                )
            ],
        )
        return obj, TokenUsage(input_tokens=100, output_tokens=50)  # type: ignore[return-value]

    def generate_text(
        self,
        *,
        model: str,
        system_prompt: str,
        user_prompt: str,
    ) -> tuple[str, TokenUsage]:
        self.text_calls.append({"system_prompt": system_prompt, "user_prompt": user_prompt})
        if "Design-Tree Frontier" in system_prompt:
            return (
                "❓ **Q1** - **Ledger Immutability**: Append-only entries?\n\n➡️ Yes.",
                TokenUsage(input_tokens=80, output_tokens=40),
            )
        md = (
            "# Spec: Ledger Core\n\n"
            "## Objective\nProblem & Solution.\n\n"
            "## Contracts & Tech Stack\nPython 3.11.\n\n"
            "## Commands\npytest -q\n\n"
            "## Project Structure\nsrc/\n\n"
            "## Testing Strategy\nTest external behavior across seam.\n\n"
            "## Boundaries\n- Out of Scope: UI\n- Always: test\n- Ask first: deps\n- Never: secrets\n\n"
            "## Success Criteria\n- **AC-1** Balanced entries post. Check: `pytest -q`\n"
        )
        return md, TokenUsage(input_tokens=120, output_tokens=60)

    def run_agent_with_tools(
        self,
        *,
        model: str,
        system_prompt: str,
        user_prompt: str,
        sandbox: ToolSandbox,
        max_steps: int = 20,
    ) -> AgentRunResult:
        raise NotImplementedError


class CapturingJudgeClient:
    """Mock Claude Judge capturing soul_context forwarded during audit_specification."""

    def __init__(self) -> None:
        self.audit_kwargs: dict[str, Any] = {}

    def audit_specification(self, **kwargs: Any) -> tuple[JudgeVerdict, TokenUsage]:
        self.audit_kwargs = kwargs
        return (
            JudgeVerdict(
                verdict=VerdictType.APPROVE,
                score=96,
                summary="Aligned with GLOSSARY.md, ADRs, and seams.",
                criteria_results=[CriterionResult(id="SPEC", passed=True, evidence="Complete")],
                verifier_engine="claude_spec_auditor",
                model=kwargs["model"],
            ),
            TokenUsage(input_tokens=150, output_tokens=40),
        )

    def audit_team_roster(self, **kwargs: Any) -> tuple[JudgeVerdict, TokenUsage]:
        raise NotImplementedError

    def judge_node(self, **kwargs: Any) -> tuple[JudgeVerdict, TokenUsage]:
        raise NotImplementedError


def test_collect_and_format_soul_context(tmp_path: Path) -> None:
    assert collect_soul_context(tmp_path) == {}
    assert format_soul_context({}) == ""

    (tmp_path / "GLOSSARY.md").write_text("**Posting**: Immutable ledger entry.", encoding="utf-8")
    (tmp_path / "docs" / "adr").mkdir(parents=True)
    (tmp_path / "docs" / "adr" / "0001-storage.md").write_text("# SQLite WAL", encoding="utf-8")
    (tmp_path / "specs").mkdir(parents=True)
    (tmp_path / "specs" / "GRILL_NOTES.md").write_text("Q1 settled: append-only.", encoding="utf-8")
    (tmp_path / "specs" / "PRD.md").write_text("## Problem Statement\nNeed ledger.", encoding="utf-8")

    ctx = collect_soul_context(tmp_path)
    assert list(ctx.keys()) == [
        "GLOSSARY.md",
        "specs/GRILL_NOTES.md",
        "specs/PRD.md",
        "docs/adr/0001-storage.md",
    ]
    formatted = format_soul_context(ctx)
    assert "### GLOSSARY.md" in formatted
    assert "### docs/adr/0001-storage.md" in formatted
    assert "### specs/GRILL_NOTES.md" in formatted
    assert "### specs/PRD.md" in formatted


def test_run_spec_phase_injects_soul_context_and_logs_event(tmp_path: Path) -> None:
    (tmp_path / "GLOSSARY.md").write_text("**LedgerAccount**: Double-entry account.", encoding="utf-8")
    (tmp_path / "docs" / "adr").mkdir(parents=True)
    (tmp_path / "docs" / "adr" / "0001-events.md").write_text("# Append-only events", encoding="utf-8")
    (tmp_path / "specs").mkdir(parents=True)
    (tmp_path / "specs" / "GRILL_NOTES.md").write_text("Frontier empty.", encoding="utf-8")
    (tmp_path / "specs" / "PRD.md").write_text("## User Stories\n1. As an accountant...", encoding="utf-8")

    cfg = PipelineConfig()
    store = StateStore(tmp_path / ".pipeline-state")
    gemini = CapturingGeminiClient()
    judge = CapturingJudgeClient()

    cap_map, spec_paths, verdict = run_spec_phase(
        idea="Build double-entry ledger",
        repo_dir=tmp_path,
        config=cfg,
        gemini=gemini,
        judge=judge,
        state_store=store,
    )

    assert cap_map.project_name == "ledger-app"
    assert "ledger-core" in spec_paths
    assert verdict.verdict == VerdictType.APPROVE

    # Architect and Spec Writer both received Soul context
    assert "**LedgerAccount**" in gemini.structured_prompts[0]
    assert "# Append-only events" in gemini.structured_prompts[0]
    assert "Frontier empty." in gemini.text_calls[0]["user_prompt"]
    assert "## User Stories" in gemini.text_calls[0]["user_prompt"]

    # Claude Judge received soul_context
    assert "soul_context" in judge.audit_kwargs
    assert "**LedgerAccount**" in judge.audit_kwargs["soul_context"]

    # PipelineEvent recorded soul_context_files metadata
    events = store.read_events()
    assert events[-1].event_type == "SOUL_SPEC_READY"
    assert events[-1].meta["soul_context_files"] == [
        "GLOSSARY.md",
        "docs/adr/0001-events.md",
        "specs/GRILL_NOTES.md",
        "specs/PRD.md",
    ]


def test_template_spec_passes_mandatory_section_validation() -> None:
    repo_root = Path(__file__).resolve().parent.parent
    template_md = (repo_root / "specs" / "TEMPLATE_SPEC.md").read_text(encoding="utf-8")
    assert validate_spec_markdown(template_md) == []
    assert "Problem Statement" in template_md
    assert "User Stories" in template_md
    assert "Testing Seam" in template_md
    assert "Out of Scope" in template_md


def test_run_grill_round_uses_griller_prompt_and_history(tmp_path: Path) -> None:
    (tmp_path / "GLOSSARY.md").write_text("**Tenant**: Isolated workspace.", encoding="utf-8")
    cfg = PipelineConfig()
    gemini = CapturingGeminiClient()

    out, usage = run_grill_round(
        idea="Multi-tenant billing",
        transcript=[("❓ **Q1** - **Isolation**: Per-row tenant_id?", "yes")],
        repo_dir=tmp_path,
        config=cfg,
        gemini=gemini,
    )
    assert "❓ **Q1**" in out
    assert usage.input_tokens == 80
    call = gemini.text_calls[0]
    assert "Design-Tree Frontier" in call["system_prompt"]
    assert "**Tenant**" in call["user_prompt"]
    assert "Round 1 User Answers" in call["user_prompt"]


class SequenceJudgeClient:
    """Mock Claude Judge returning a sequence of verdicts across final Soul audit passes."""

    def __init__(self, verdicts: list[JudgeVerdict]) -> None:
        self._verdicts = list(verdicts)
        self.calls: list[dict[str, Any]] = []

    def audit_specification(self, **kwargs: Any) -> tuple[JudgeVerdict, TokenUsage]:
        self.calls.append(kwargs)
        idx = min(len(self.calls) - 1, len(self._verdicts) - 1)
        return self._verdicts[idx], TokenUsage(input_tokens=110, output_tokens=35)

    def audit_team_roster(self, **kwargs: Any) -> tuple[JudgeVerdict, TokenUsage]:
        raise NotImplementedError

    def judge_node(self, **kwargs: Any) -> tuple[JudgeVerdict, TokenUsage]:
        raise NotImplementedError


def _write_minimal_soul_artifacts(repo: Path) -> None:
    specs_dir = repo / "specs"
    specs_dir.mkdir(parents=True, exist_ok=True)
    cap_map = CapabilityMap(
        project_name="ledger-app",
        objective="Double-entry ledger.",
        tech_stack=["Python 3.11"],
        modules=[
            CapabilityModule(
                module_id="ledger-core",
                title="Ledger Core",
                responsibility="Post balanced entries across a single seam.",
                depends_on=[],
                contracts=["post_entry(entry) -> Receipt"],
                verify_cmd="pytest -q",
            )
        ],
    )
    (specs_dir / "CAPABILITY_MAP.yaml").write_text(
        yaml.safe_dump(cap_map.model_dump(mode="json"), sort_keys=False),
        encoding="utf-8",
    )
    (specs_dir / "SPEC-ledger-core.md").write_text(
        "# Spec: Ledger Core\n\n"
        "## Objective\nProblem & Solution.\n\n"
        "## Contracts & Tech Stack\nPython 3.11.\n\n"
        "## Commands\npytest -q\n\n"
        "## Project Structure\nsrc/\n\n"
        "## Testing Strategy\nExternal behavior across seam.\n\n"
        "## Boundaries\n- Out of Scope: UI\n- Always: test\n- Ask first: deps\n- Never: secrets\n\n"
        "## Success Criteria\n- **AC-1** Works. Check: `pytest -q`\n",
        encoding="utf-8",
    )


def test_final_claude_soul_audit_bootstraps_state_and_tracks_attempts(tmp_path: Path) -> None:
    _write_minimal_soul_artifacts(tmp_path)
    (tmp_path / "GLOSSARY.md").write_text("**Posting**: Immutable entry.", encoding="utf-8")

    cfg = PipelineConfig()
    store = StateStore(tmp_path / ".pipeline-state")
    judge = SequenceJudgeClient(
        [
            JudgeVerdict(
                verdict=VerdictType.CHANGES_REQUESTED,
                score=68,
                summary="Missing error mode in contracts.",
                criteria_results=[CriterionResult(id="SPEC", passed=False, evidence="Needs error mode")],
                blocking_issues=["Document error modes in Contracts & Tech Stack."],
                model=cfg.models.judge,
            ),
            JudgeVerdict(
                verdict=VerdictType.APPROVE,
                score=94,
                summary="Ready for human approval.",
                criteria_results=[CriterionResult(id="SPEC", passed=True, evidence="All clear")],
                model=cfg.models.judge,
            ),
        ]
    )

    v1, sha1 = run_soul_final_claude_audit(repo_dir=tmp_path, config=cfg, judge=judge, state_store=store)
    assert v1.verdict == VerdictType.CHANGES_REQUESTED
    assert v1.attempt == 1
    state1 = store.load_state()
    assert state1 is not None
    assert state1.last_soul_audit_sha == sha1
    assert state1.last_soul_audit_verdict == VerdictType.CHANGES_REQUESTED
    assert state1.last_soul_audit_score == 68
    assert state1.nodes["spec-ledger-core"].status == NodeStatus.CHANGES_REQUESTED
    assert (tmp_path / ".zeroshot" / "plans" / "spec-ledger-core.md").is_file()

    # Second pass after fixing spec -> APPROVE
    v2, sha2 = run_soul_final_claude_audit(repo_dir=tmp_path, config=cfg, judge=judge, state_store=store)
    assert v2.verdict == VerdictType.APPROVE
    assert v2.attempt == 2
    assert sha2 == sha1
    reviews = store.list_reviews("spec-soul-audit")
    assert [r.attempt for r in reviews] == [1, 2]
    state2 = store.load_state()
    assert state2 is not None
    assert state2.last_soul_audit_verdict == VerdictType.APPROVE
    assert state2.last_soul_audit_score == 94
    assert state2.nodes["spec-ledger-core"].status == NodeStatus.AWAITING_APPROVAL
    events = store.read_events()
    assert [e.event_type for e in events] == ["SOUL_CLAUDE_FINAL_AUDIT", "SOUL_CLAUDE_FINAL_AUDIT"]


def test_final_claude_soul_audit_downgrades_below_min_approve_score(tmp_path: Path) -> None:
    _write_minimal_soul_artifacts(tmp_path)
    cfg = PipelineConfig()
    cfg.verification.min_approve_score = 85
    store = StateStore(tmp_path / ".pipeline-state")
    judge = SequenceJudgeClient(
        [
            JudgeVerdict(
                verdict=VerdictType.APPROVE,
                score=79,
                summary="Almost good.",
                criteria_results=[CriterionResult(id="SPEC", passed=True, evidence="Minor gaps")],
                model=cfg.models.judge,
            )
        ]
    )

    verdict, _ = run_soul_final_claude_audit(repo_dir=tmp_path, config=cfg, judge=judge, state_store=store)
    assert verdict.verdict == VerdictType.CHANGES_REQUESTED
    assert any("min_approve_score=85" in issue for issue in verdict.blocking_issues)


def test_approve_spec_enforces_final_claude_pass_before_unlocking_bones(tmp_path: Path) -> None:
    _write_minimal_soul_artifacts(tmp_path)
    cfg = PipelineConfig()
    store = StateStore(tmp_path / ".pipeline-state")
    judge = SequenceJudgeClient(
        [
            JudgeVerdict(
                verdict=VerdictType.CHANGES_REQUESTED,
                score=62,
                summary="Ambiguous seam.",
                criteria_results=[CriterionResult(id="SPEC", passed=False, evidence="Fix seam")],
                blocking_issues=["Clarify testing seam."],
                model=cfg.models.judge,
            ),
            JudgeVerdict(
                verdict=VerdictType.APPROVE,
                score=92,
                summary="Seam clarified.",
                criteria_results=[CriterionResult(id="SPEC", passed=True, evidence="Verified")],
                model=cfg.models.judge,
            ),
        ]
    )

    with pytest.raises(RuntimeError, match="Final Claude Soul audit rejected approval"):
        approve_spec(store, repo_dir=tmp_path, config=cfg, judge=judge, require_claude_pass=True)

    rejected_state = store.load_state()
    assert rejected_state is not None
    assert rejected_state.spec_approved is False
    assert rejected_state.phase_label == "soul"

    approved_state = approve_spec(
        store, repo_dir=tmp_path, config=cfg, judge=judge, require_claude_pass=True
    )
    assert approved_state.spec_approved is True
    assert approved_state.phase_label == "bones"
    assert approved_state.nodes["spec-ledger-core"].status == NodeStatus.DONE
