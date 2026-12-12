# App Factory Guard — Mandatory Runtime Rules

Applies ONLY when the active workspace/directory is an **App Factory target project** (contains both `pipeline.config.yaml` and `.pipeline-state/state.json` for a target project, not the central `agentic-dev-pipeline` engine itself).

## 1. Elephant & Minnows (Context Hygiene)
- The main conversation is **Elephant** only: maintain the DAG, node statuses, and compact receipts (`<= 2 KB`).
- Do **not** implement module code or run lengthy debug loops directly in the main Elephant chat. Delegate ready DAG nodes to isolated **Minnow** workers via `invoke_subagent` (bounded by `max_parallel_workers`), and verify/commit via `app-factory verify-node --repo-dir "<repo>" --node-id "<id>" --commit-on-approve --push`.

## 2. 300k Soft Drain & Rollover
- Once the conversation context reaches `soft_drain_tokens` (default `300,000`), enter `DRAINING`:
  - **NEVER** start new DAG nodes or call `invoke_subagent` (enforced mechanically by `PreToolUse`).
  - Wait **only** for already running in-flight tasks/subagents to finish.
  - Immediately run `app-factory rollover --repo-dir "<repo>" --execution-mode antigravity_native --push-state` to open a fresh window chat and end the current window cleanly.

## 3. Zero-Stop Autonomy
- After `spec_approved: true` (Soul approved), **NEVER stop** for progress reports, Step 2 → Step 3 transitions, DAG wave transitions, build/test failures, or Judge `CHANGES_REQUESTED`.
- Stopping is allowed **ONLY** when:
  1. `phase_label == "completed"` (all DAG nodes `DONE`),
  2. Rollover to a fresh chat succeeded (`ROLLOVER_CHAT_OPENED`), or
  3. An explicit human permission/decision is strictly required — in which case you **MUST** include the literal marker `[HUMAN_BLOCKER]` and state the exact decision/permission needed from the user.
- Always pass `NotificationTimeoutSeconds` on non-daemon `run_command` calls, and stop temporary DB/Redis daemons immediately after tests finish.
