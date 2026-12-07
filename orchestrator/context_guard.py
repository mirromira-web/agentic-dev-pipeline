"""400k Context Window Guard implementing Drain & Rollover for the Elephant orchestrator."""

from __future__ import annotations

from orchestrator.models import (
    ActiveMinnowInfo,
    ElephantState,
    HandoffSnapshot,
    MinnowReceipt,
    NodeStatus,
    OrchestratorPhase,
    PipelineState,
    RolloverRecord,
    utc_now_iso,
)


class ContextWindowGuard:
    """Monitors the Elephant orchestrator's context window and enforces safe Drain & Rollover."""

    def __init__(
        self,
        window_index: int = 1,
        soft_drain_tokens: int = 300000,
        hard_cap_tokens: int = 400000,
        max_parallel_workers: int = 3,
        max_receipt_chars: int = 2048,
        initial_tokens: int = 0,
        rollover_history: list[RolloverRecord] | None = None,
    ) -> None:
        if soft_drain_tokens > hard_cap_tokens:
            raise ValueError("soft_drain_tokens must be <= hard_cap_tokens")
        self.window_index = window_index
        self.soft_drain_tokens = soft_drain_tokens
        self.hard_cap_tokens = hard_cap_tokens
        self.max_parallel_workers = max_parallel_workers
        self.max_receipt_chars = max_receipt_chars
        self.session_context_tokens = initial_tokens
        self.phase = OrchestratorPhase.DISPATCHING
        self.active_minnows: dict[str, ActiveMinnowInfo] = {}
        self.completed_in_window: list[str] = []
        self.receipts_in_window: list[MinnowReceipt] = []
        self.rollover_history: list[RolloverRecord] = list(rollover_history or [])
        self._tokens_at_drain: int | None = None
        if self.session_context_tokens >= self.soft_drain_tokens:
            self._enter_draining()

    def _enter_draining(self) -> None:
        if self.phase != OrchestratorPhase.DRAINING:
            self.phase = OrchestratorPhase.DRAINING
            self._tokens_at_drain = self.session_context_tokens

    def record_tokens(self, tokens: int) -> OrchestratorPhase:
        """Add observed tokens to the current Elephant window and trigger DRAINING at threshold."""
        if tokens < 0:
            raise ValueError("tokens must be non-negative")
        self.session_context_tokens += tokens
        if self.session_context_tokens >= self.soft_drain_tokens:
            self._enter_draining()
        return self.phase

    def estimate_and_record(self, text: str) -> OrchestratorPhase:
        """Estimate tokens (~4 chars/token) for a compact message/receipt and record them."""
        estimated = max(1, (len(text) + 3) // 4)
        return self.record_tokens(estimated)

    def can_dispatch(self) -> bool:
        """Return True only when under threshold, in DISPATCHING phase, and below concurrency cap."""
        if self.phase != OrchestratorPhase.DISPATCHING:
            return False
        if self.session_context_tokens >= self.soft_drain_tokens:
            self._enter_draining()
            return False
        return len(self.active_minnows) < self.max_parallel_workers

    def register_minnow(
        self,
        node_id: str,
        role_id: str,
        worker_instance: str,
        stage: str = "developer",
    ) -> ActiveMinnowInfo:
        """Register an in-flight minnow. Refuses dispatch if guard is draining or capped."""
        if not self.can_dispatch():
            raise RuntimeError(
                f"Cannot dispatch '{node_id}': phase={self.phase.value}, "
                f"tokens={self.session_context_tokens}/{self.soft_drain_tokens}, "
                f"active={len(self.active_minnows)}/{self.max_parallel_workers}"
            )
        info = ActiveMinnowInfo(
            node_id=node_id,
            role_id=role_id,
            worker_instance=worker_instance,
            stage=stage,
        )
        self.active_minnows[node_id] = info
        return info

    def update_minnow_stage(self, node_id: str, stage: str) -> None:
        """Update stage label for an active minnow."""
        if node_id in self.active_minnows:
            self.active_minnows[node_id].stage = stage

    def finish_minnow(self, receipt: MinnowReceipt) -> MinnowReceipt:
        """Finalize an active minnow, enforce compact receipt size, and record its summary tokens."""
        self.active_minnows.pop(receipt.node_id, None)
        compact_summary = receipt.diff_summary[: self.max_receipt_chars]
        compact_receipt = receipt.model_copy(update={"diff_summary": compact_summary})
        self.completed_in_window.append(compact_receipt.node_id)
        self.receipts_in_window.append(compact_receipt)
        # Elephant only ingests the compact JSON receipt, never the minnow's full context!
        receipt_json = compact_receipt.model_dump_json()
        self.estimate_and_record(receipt_json[: self.max_receipt_chars])
        return compact_receipt

    def ready_for_rollover(self) -> bool:
        """True when context threshold triggered DRAINING and all active minnows have finished."""
        return self.phase == OrchestratorPhase.DRAINING and len(self.active_minnows) == 0

    def to_elephant_state(self) -> ElephantState:
        """Export current guard status as ElephantState for telemetry."""
        return ElephantState(
            window_index=self.window_index,
            phase=self.phase,
            session_context_tokens=self.session_context_tokens,
            soft_drain_tokens=self.soft_drain_tokens,
            hard_cap_tokens=self.hard_cap_tokens,
            active_minnows=list(self.active_minnows.values()),
            rollover_history=list(self.rollover_history),
        )

    def build_handoff(
        self,
        state: PipelineState,
        reason: str = "context_rollover_400k",
    ) -> HandoffSnapshot:
        """Build a compact handoff snapshot and advance phase to ROLLOVER."""
        if self.active_minnows:
            raise RuntimeError(
                f"Cannot build handoff while active minnows remain: {list(self.active_minnows)}"
            )
        completed_ids = [
            nid for nid, rt in state.nodes.items() if rt.status == NodeStatus.DONE
        ]
        blocked_ids = [
            nid for nid, rt in state.nodes.items() if rt.status == NodeStatus.BLOCKED
        ]
        pending_ids = [
            nid
            for nid, rt in state.nodes.items()
            if rt.status not in (NodeStatus.DONE, NodeStatus.BLOCKED)
        ]

        record = RolloverRecord(
            window_index=self.window_index,
            closed_at=utc_now_iso(),
            tokens_at_drain=self._tokens_at_drain or self.session_context_tokens,
            tokens_at_close=self.session_context_tokens,
            completed_nodes_in_window=list(self.completed_in_window),
            reason=reason,
        )
        self.rollover_history.append(record)
        self.phase = OrchestratorPhase.ROLLOVER

        summary = (
            f"Window #{self.window_index} closed ({reason}) at "
            f"{self.session_context_tokens} tokens. "
            f"Done={len(completed_ids)}, Blocked={len(blocked_ids)}, Remaining={len(pending_ids)}."
        )
        return HandoffSnapshot(
            window_index=self.window_index,
            next_window_index=self.window_index + 1,
            reason=reason,
            completed_node_ids=completed_ids,
            blocked_node_ids=blocked_ids,
            pending_node_ids=pending_ids,
            compact_summary=summary,
            last_receipts=self.receipts_in_window[-10:],
        )
