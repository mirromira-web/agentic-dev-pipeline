"""Phase 3 (Meat / Мясо): Elephant Orchestrator with Elephant & Minnows + 400k Drain & Rollover."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from pathlib import Path

from orchestrator.agents.minnow import MinnowOutcome, MinnowRunner
from orchestrator.config import PipelineConfig
from orchestrator.context_guard import ContextWindowGuard
from orchestrator.dag import get_runnable_nodes, is_pipeline_finished
from orchestrator.models import (
    DynamicRoleDef,
    GraphNode,
    HandoffSnapshot,
    NodeStatus,
    OrchestratorPhase,
    PipelineEvent,
    PipelineState,
    utc_now_iso,
)
from orchestrator.state_store import StateStore


@dataclass
class WindowRunResult:
    """Exit status of a single Elephant orchestrator window."""

    status: str  # COMPLETED | ROLLOVER_REQUIRED | TIME_BUDGET_REACHED | BLOCKED_STALL
    window_index: int
    handoff: HandoffSnapshot | None
    state: PipelineState


class ElephantOrchestrator:
    """Dispatches rigid DAG nodes to isolated Minnow workers while guarding the 400k window."""

    def __init__(
        self,
        *,
        config: PipelineConfig,
        state_store: StateStore,
        minnow_runner: MinnowRunner,
    ) -> None:
        self.config = config
        self.state_store = state_store
        self.minnow_runner = minnow_runner

    def _resolve_roles(self, state: PipelineState, node: GraphNode) -> tuple[DynamicRoleDef, DynamicRoleDef | None]:
        assert state.roster is not None, "TeamRoster missing; run Bones phase first."
        qa_role = next((r for r in state.roster.roles if r.is_qa), None)
        worker_roles = [r for r in state.roster.roles if not r.is_qa] or state.roster.roles
        role = next((r for r in worker_roles if r.role_id == node.assigned_role), worker_roles[0])
        return role, qa_role

    async def run_window(
        self,
        *,
        max_minutes: int | None = None,
        elephant_tokens_per_dispatch: int = 1200,
    ) -> WindowRunResult:
        """Execute one clean Elephant orchestrator window until DAG completes, drains, or hits time cap."""
        state = self.state_store.load_state()
        if state is None or not state.bones_ready or state.roster is None:
            raise RuntimeError("Bones phase must complete before running the Elephant orchestrator.")

        handoff = self.state_store.load_handoff()
        if handoff is not None:
            window_index = handoff.next_window_index
            initial_tokens = max(500, len(handoff.model_dump_json()) // 4)
            self.state_store.clear_handoff()
            self.state_store.append_event(
                PipelineEvent(
                    level="info",
                    window_index=window_index,
                    role="elephant",
                    event_type="WINDOW_RESUMED",
                    message=f"Opened fresh Elephant window #{window_index} from handoff: {handoff.compact_summary}",
                )
            )
        else:
            window_index = state.elephant.window_index
            initial_tokens = 0

        guard = ContextWindowGuard(
            window_index=window_index,
            soft_drain_tokens=self.config.orchestrator_context.soft_drain_tokens,
            hard_cap_tokens=self.config.orchestrator_context.hard_cap_tokens,
            max_parallel_workers=self.config.team_limits.max_parallel_workers,
            max_receipt_chars=self.config.orchestrator_context.max_receipt_chars,
            initial_tokens=initial_tokens,
            rollover_history=state.elephant.rollover_history,
        )
        state.elephant = guard.to_elephant_state()
        self.state_store.save_state(state)

        deadline = time.monotonic() + (max_minutes or self.config.execution.max_job_minutes) * 60
        running_tasks: dict[str, asyncio.Task[MinnowOutcome]] = {}
        iteration_counter = sum(1 for rt in state.nodes.values() if rt.status == NodeStatus.DONE)
        role_counters: dict[str, int] = {}

        def _sync_elephant_to_state() -> None:
            state.elephant = guard.to_elephant_state()
            self.state_store.save_state(state)

        def _on_stage(node_id: str, stage: str, attempt: int) -> None:
            guard.update_minnow_stage(node_id, stage)
            rt = state.nodes[node_id]
            rt.attempt = attempt
            rt.updated_at = utc_now_iso()
            state.elephant = guard.to_elephant_state()
            self.state_store.save_state(state)

        while True:
            time_left = deadline - time.monotonic()
            # 1. Dispatch ready DAG nodes while guard permits and time remains
            if time_left > 60 and guard.can_dispatch():
                runnable = get_runnable_nodes(state.graph, state)
                for node in runnable:
                    if node.id in running_tasks:
                        continue
                    if not guard.can_dispatch():
                        break
                    role, qa_role = self._resolve_roles(state, node)
                    idx = (role_counters.get(role.role_id, 0) % role.count) + 1
                    role_counters[role.role_id] = idx
                    worker_instance = f"{role.role_id}#{idx}"

                    guard.register_minnow(node.id, role.role_id, worker_instance)
                    guard.record_tokens(elephant_tokens_per_dispatch)

                    rt = state.nodes[node.id]
                    rt.status = NodeStatus.IN_PROGRESS
                    rt.active_role = role.role_id
                    rt.worker_instance = worker_instance
                    rt.started_at = rt.started_at or utc_now_iso()
                    rt.updated_at = utc_now_iso()

                    iteration_counter += 1
                    iter_num = iteration_counter
                    self.state_store.append_event(
                        PipelineEvent(
                            level="info",
                            window_index=window_index,
                            node_id=node.id,
                            role=worker_instance,
                            event_type="MINNOW_DISPATCHED",
                            message=f"Dispatched `{node.id}` to `{worker_instance}`.",
                        )
                    )

                    task = asyncio.create_task(
                        asyncio.to_thread(
                            self.minnow_runner.execute_node,
                            node=node,
                            role=role,
                            qa_role=qa_role,
                            worker_instance=worker_instance,
                            iteration_num=iter_num,
                            on_stage=_on_stage,
                        )
                    )
                    running_tasks[node.id] = task
                _sync_elephant_to_state()

            # 2. If nothing is running right now, determine why and exit cleanly
            if not running_tasks:
                if guard.ready_for_rollover():
                    snap = guard.build_handoff(state, reason="context_rollover_400k")
                    self.state_store.save_handoff(snap)
                    _sync_elephant_to_state()
                    self.state_store.append_event(
                        PipelineEvent(
                            level="warn",
                            window_index=window_index,
                            role="elephant",
                            event_type="CONTEXT_ROLLOVER",
                            message=snap.compact_summary,
                        )
                    )
                    return WindowRunResult(
                        status="ROLLOVER_REQUIRED",
                        window_index=window_index,
                        handoff=snap,
                        state=state,
                    )

                if is_pipeline_finished(state.graph, state):
                    all_done = all(rt.status == NodeStatus.DONE for rt in state.nodes.values())
                    state.phase_label = "completed" if all_done else "meat"
                    guard.phase = OrchestratorPhase.COMPLETED
                    _sync_elephant_to_state()
                    return WindowRunResult(
                        status="COMPLETED" if all_done else "BLOCKED_STALL",
                        window_index=window_index,
                        handoff=None,
                        state=state,
                    )

                if time_left <= 60:
                    snap = guard.build_handoff(state, reason="job_time_budget_reached")
                    self.state_store.save_handoff(snap)
                    _sync_elephant_to_state()
                    return WindowRunResult(
                        status="TIME_BUDGET_REACHED",
                        window_index=window_index,
                        handoff=snap,
                        state=state,
                    )
                break

            # 3. Wait for at least one active Minnow to complete
            done_tasks, _ = await asyncio.wait(
                running_tasks.values(), return_when=asyncio.FIRST_COMPLETED
            )
            completed_keys = [nid for nid, t in running_tasks.items() if t in done_tasks]
            for nid in completed_keys:
                task = running_tasks.pop(nid)
                outcome = await task
                compact_receipt = guard.finish_minnow(outcome.receipt)

                rt = state.nodes[nid]
                rt.status = compact_receipt.status
                rt.branch = compact_receipt.branch
                rt.pr_url = compact_receipt.pr_url
                rt.tag = compact_receipt.tag
                rt.attempt = compact_receipt.attempt
                rt.last_verdict = compact_receipt.judge_verdict
                rt.last_score = compact_receipt.judge_score
                rt.updated_at = utc_now_iso()
                if compact_receipt.status == NodeStatus.BLOCKED:
                    rt.error = compact_receipt.diff_summary

                state.token_usage["gemini"].input_tokens += outcome.gemini_tokens.input_tokens
                state.token_usage["gemini"].output_tokens += outcome.gemini_tokens.output_tokens
                state.token_usage["claude"].input_tokens += outcome.claude_tokens.input_tokens
                state.token_usage["claude"].output_tokens += outcome.claude_tokens.output_tokens

                self.state_store.append_event(
                    PipelineEvent(
                        level="success" if compact_receipt.status == NodeStatus.DONE else "error",
                        window_index=window_index,
                        node_id=nid,
                        role=compact_receipt.worker_instance,
                        event_type="MINNOW_FINISHED",
                        message=(
                            f"`{nid}` -> {compact_receipt.status.value} "
                            f"(Judge: {compact_receipt.judge_score or 0}/100)"
                        ),
                    )
                )

            _sync_elephant_to_state()

            # 4. If DRAINING finished all active minnows, trigger immediate Rollover!
            if guard.ready_for_rollover():
                snap = guard.build_handoff(state, reason="context_rollover_400k")
                self.state_store.save_handoff(snap)
                _sync_elephant_to_state()
                self.state_store.append_event(
                    PipelineEvent(
                        level="warn",
                        window_index=window_index,
                        role="elephant",
                        event_type="CONTEXT_ROLLOVER",
                        message=snap.compact_summary,
                    )
                )
                return WindowRunResult(
                    status="ROLLOVER_REQUIRED",
                    window_index=window_index,
                    handoff=snap,
                    state=state,
                )

        return WindowRunResult(
            status="COMPLETED",
            window_index=window_index,
            handoff=None,
            state=state,
        )
