# App Factory — Agent & Pipeline Rules

## Architecture Principles
- **Central Engine → Clean Target Projects**:
  - `agentic-dev-pipeline` is the single reusable engine (package `orchestrator` with bundled `orchestrator/prompts/*.md`, `.github/workflows/reusable-*.yml`, `dashboard/`, `scripts/`).
  - Target projects stay clean: they only contain `pipeline.config.yaml`, thin caller workflows (`.github/workflows/app-factory*.yml`), `specs/`, `graph/`, and `.zeroshot/`. Base prompts come from `orchestrator/prompts/*.md` with optional per-project overrides in `<target>/prompts/`.
- **Soul → Bones → Meat**:
  1. Never build code or generate `TEAM_ROSTER.yaml` before `spec_approved: true`.
  2. `graph/PROJECT_GRAPH.yaml` is a strict acyclic DAG validated with Kahn's algorithm.
  3. Elephant orchestrator (`orchestrator/agents/elephant.py`) holds ONLY the graph, status matrix, and compact receipts (<= 2 KB).
  4. When Elephant context reaches `soft_drain_tokens` (300k) / `hard_cap_tokens` (400k), enter `DRAINING`, halt new dispatches, await in-flight minnows, write `handoff.json`, and roll over to a fresh window/chat (`app-factory rollover` / `ConversationService` locally, or fresh job in GitHub Actions).
  5. Judge (`ClaudeJudgeClient` / `ZeroshotVerifierAdapter`) runs with strictly isolated context—NEVER pass Gemini worker conversation history or thoughts to the Judge.
  6. **Zero-Stop Autonomy**: After `spec_approved: true`, never pause for progress reports, wave transitions, or recoverable errors; stop ONLY on completion, completed rollover, or an explicit `[HUMAN_BLOCKER]` requiring user permission/decision. Mechanically enforced in Antigravity via `plugins/app-factory-guard` (`scripts/install-guard-plugin.ps1`).

## Commands
- Python tests: `.venv\Scripts\pytest.exe -v`
- Dashboard build: `cd dashboard; npm ci; npx tsc --noEmit; npm run build`
- Install mechanical Antigravity guard plugin: `powershell -ExecutionPolicy Bypass -File .\scripts\install-guard-plugin.ps1`
- CLI: `app-factory --help` (pass `--repo-dir <path>` when operating on a target project; includes `check-context`, `rollover`, `verify-node`)
