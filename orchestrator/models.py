"""Pydantic v2 data models for the Spec-Driven Agentic Dev Pipeline."""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field


def utc_now_iso() -> str:
    """Return an ISO-8601 UTC timestamp string."""
    return datetime.now(timezone.utc).isoformat()


class GraphLayer(str, Enum):
    """Lifecycle layer of a node in the rigid project graph."""

    SOUL = "soul"
    BONES = "bones"
    MEAT = "meat"


class NodeStatus(str, Enum):
    """Execution status of a graph node."""

    PENDING = "PENDING"
    AWAITING_APPROVAL = "AWAITING_APPROVAL"
    IN_PROGRESS = "IN_PROGRESS"
    CHANGES_REQUESTED = "CHANGES_REQUESTED"
    DONE = "DONE"
    BLOCKED = "BLOCKED"


class OrchestratorPhase(str, Enum):
    """Execution phase of the Elephant orchestrator window."""

    IDLE = "IDLE"
    AWAITING_APPROVAL = "AWAITING_APPROVAL"
    DISPATCHING = "DISPATCHING"
    DRAINING = "DRAINING"
    ROLLOVER = "ROLLOVER"
    COMPLETED = "COMPLETED"


class VerdictType(str, Enum):
    """Structured verdict emitted by Zeroshot / Claude Judge."""

    APPROVE = "APPROVE"
    CHANGES_REQUESTED = "CHANGES_REQUESTED"
    ESCALATE = "ESCALATE"


class AcceptanceCriterion(BaseModel):
    """Measurable acceptance criterion bound to a concrete check."""

    id: str = Field(..., description="Unique criterion id, e.g. AC-1")
    statement: str = Field(..., description="Observable expected behavior")
    check: str = Field(..., description="Executable command or verification check")
    manual: bool = Field(default=False, description="Whether check requires human/manual step")


class GraphNode(BaseModel):
    """Single atomic unit of work in the rigid project DAG."""

    id: str = Field(..., pattern=r"^[a-z0-9][a-z0-9\-_]*$")
    title: str
    layer: GraphLayer
    module_id: str
    description: str
    depends_on: list[str] = Field(default_factory=list)
    assigned_role: Optional[str] = None
    artifact_paths: list[str] = Field(default_factory=list)
    verify_cmd: str = "pytest -q"
    acceptance_criteria: list[AcceptanceCriterion] = Field(default_factory=list)


class ProjectGraph(BaseModel):
    """Rigid element/process DAG generated from the approved specification."""

    project_name: str
    version: str = "1.0"
    nodes: list[GraphNode] = Field(default_factory=list)


class CapabilityModule(BaseModel):
    """High-level capability module in CAPABILITY_MAP.yaml."""

    module_id: str = Field(..., pattern=r"^[a-z0-9][a-z0-9\-]*$")
    title: str
    responsibility: str
    depends_on: list[str] = Field(default_factory=list)
    contracts: list[str] = Field(default_factory=list)
    verify_cmd: str = "pytest -q"


class CapabilityMap(BaseModel):
    """Phase 0 capability map before module specs and rigid graph are generated."""

    project_name: str
    objective: str
    tech_stack: list[str] = Field(default_factory=list)
    modules: list[CapabilityModule] = Field(default_factory=list)


class DynamicRoleDef(BaseModel):
    """Dynamically generated worker or QA role in TEAM_ROSTER.yaml."""

    role_id: str = Field(..., pattern=r"^[a-z0-9][a-z0-9\-_]*$")
    title: str
    provider: Literal["google"] = "google"
    model: str = "gemini-2.5-pro"
    count: int = Field(default=1, ge=1)
    assigned_modules: list[str] = Field(default_factory=list)
    assigned_nodes: list[str] = Field(default_factory=list)
    allowed_paths: list[str] = Field(default_factory=lambda: ["src/**", "tests/**"])
    prompt_file: str
    is_qa: bool = False


class JudgeRoleDef(BaseModel):
    """Independent cross-provider Judge role with strictly isolated context."""

    role_id: str = "claude-judge"
    title: str = "Independent Judge (Zeroshot + Claude)"
    provider: Literal["anthropic"] = "anthropic"
    model: str = "claude-sonnet-4-5"
    isolated_context: Literal[True] = True


class TeamRoster(BaseModel):
    """Dynamic team composition generated after spec approval."""

    generated_from_spec_sha: str
    roles: list[DynamicRoleDef] = Field(default_factory=list)
    judge: JudgeRoleDef = Field(default_factory=JudgeRoleDef)


class CriterionResult(BaseModel):
    """Verification outcome for a single AC-* criterion."""

    id: str
    passed: bool
    evidence: str


class JudgeVerdict(BaseModel):
    """Structured review verdict from Zeroshot / Claude Judge."""

    verdict: VerdictType
    score: int = Field(..., ge=0, le=100)
    summary: str
    criteria_results: list[CriterionResult] = Field(default_factory=list)
    blocking_issues: list[str] = Field(default_factory=list)
    suggestions: list[str] = Field(default_factory=list)
    verifier_engine: str = "claude_direct"
    model: str = "claude-sonnet-4-5"
    attempt: int = 1


class MinnowReceipt(BaseModel):
    """Compact execution receipt returned by an ephemeral Minnow worker to the Elephant."""

    node_id: str
    role_id: str
    worker_instance: str
    status: NodeStatus
    commit_sha: Optional[str] = None
    branch: Optional[str] = None
    pr_url: Optional[str] = None
    tag: Optional[str] = None
    diff_summary: str = ""
    test_passed: bool = False
    judge_verdict: Optional[VerdictType] = None
    judge_score: Optional[int] = None
    tokens_used: int = 0
    attempt: int = 1


class RolloverRecord(BaseModel):
    """Audit record of a 400k Elephant context window rollover."""

    window_index: int
    closed_at: str = Field(default_factory=utc_now_iso)
    tokens_at_drain: int
    tokens_at_close: int
    completed_nodes_in_window: list[str] = Field(default_factory=list)
    reason: str = "context_rollover_400k"


class ActiveMinnowInfo(BaseModel):
    """Currently running minnow tracked by the Elephant."""

    node_id: str
    role_id: str
    worker_instance: str
    started_at: str = Field(default_factory=utc_now_iso)
    stage: str = "developer"


class ElephantState(BaseModel):
    """Live state of the Elephant orchestrator and 400k Context Guard."""

    window_index: int = 1
    phase: OrchestratorPhase = OrchestratorPhase.IDLE
    session_context_tokens: int = 0
    soft_drain_tokens: int = 360000
    hard_cap_tokens: int = 400000
    active_minnows: list[ActiveMinnowInfo] = Field(default_factory=list)
    rollover_history: list[RolloverRecord] = Field(default_factory=list)


class NodeRuntimeState(BaseModel):
    """Live runtime tracking for a single GraphNode."""

    node_id: str
    status: NodeStatus = NodeStatus.PENDING
    active_role: Optional[str] = None
    worker_instance: Optional[str] = None
    attempt: int = 0
    branch: Optional[str] = None
    pr_url: Optional[str] = None
    tag: Optional[str] = None
    last_verdict: Optional[VerdictType] = None
    last_score: Optional[int] = None
    started_at: Optional[str] = None
    updated_at: str = Field(default_factory=utc_now_iso)
    error: Optional[str] = None


class PipelineEvent(BaseModel):
    """Append-only event log entry stored in events.jsonl."""

    ts: str = Field(default_factory=utc_now_iso)
    level: Literal["info", "warn", "error", "success"] = "info"
    window_index: int = 1
    node_id: Optional[str] = None
    role: Optional[str] = None
    event_type: str
    message: str
    meta: dict[str, Any] = Field(default_factory=dict)


class HandoffSnapshot(BaseModel):
    """Compact state handoff serialized before opening a fresh Elephant window."""

    window_index: int
    next_window_index: int
    created_at: str = Field(default_factory=utc_now_iso)
    reason: str
    completed_node_ids: list[str] = Field(default_factory=list)
    blocked_node_ids: list[str] = Field(default_factory=list)
    pending_node_ids: list[str] = Field(default_factory=list)
    compact_summary: str
    last_receipts: list[MinnowReceipt] = Field(default_factory=list)


class ProviderTokens(BaseModel):
    """Cumulative token counters for a provider."""

    input_tokens: int = 0
    output_tokens: int = 0


class PipelineState(BaseModel):
    """Top-level pipeline telemetry state synced to pipeline-state/state.json."""

    project_name: str
    phase_label: Literal["soul", "bones", "meat", "completed"] = "soul"
    spec_approved: bool = False
    bones_ready: bool = False
    last_soul_audit_sha: Optional[str] = None
    last_soul_audit_verdict: Optional[VerdictType] = None
    last_soul_audit_score: Optional[int] = None
    graph: ProjectGraph = Field(default_factory=lambda: ProjectGraph(project_name="unnamed"))
    roster: Optional[TeamRoster] = None
    elephant: ElephantState = Field(default_factory=ElephantState)
    nodes: dict[str, NodeRuntimeState] = Field(default_factory=dict)
    token_usage: dict[str, ProviderTokens] = Field(
        default_factory=lambda: {
            "gemini": ProviderTokens(),
            "claude": ProviderTokens(),
        }
    )
    updated_at: str = Field(default_factory=utc_now_iso)
