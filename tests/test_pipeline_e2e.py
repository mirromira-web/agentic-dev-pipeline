"""Full offline E2E test: Soul -> Approval Gate -> Bones -> Meat (Elephant 400k Rollover + Judge)."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any, TypeVar

import pytest
from pydantic import BaseModel

from orchestrator.agents.bones_pipeline import run_bones_phase
from orchestrator.agents.elephant import ElephantOrchestrator
from orchestrator.agents.minnow import MinnowRunner
from orchestrator.agents.spec_pipeline import approve_spec, run_spec_phase
from orchestrator.config import PipelineConfig
from orchestrator.llm.claude_judge import assert_isolated_context
from orchestrator.llm.gemini_client import AgentRunResult, TokenUsage
from orchestrator.llm.zeroshot_adapter import ZeroshotVerifierAdapter
from orchestrator.models import (
    AcceptanceCriterion,
    CapabilityMap,
    CapabilityModule,
    CriterionResult,
    DynamicRoleDef,
    GraphLayer,
    GraphNode,
    JudgeVerdict,
    NodeStatus,
    ProjectGraph,
    TeamRoster,
    VerdictType,
)
from orchestrator.state_store import StateStore, sync_to_state_branch
from orchestrator.tools import ToolSandbox

T = TypeVar("T", bound=BaseModel)


class MockGeminiClient:
    """Deterministic Gemini mock that builds CapabilityMap, ProjectGraph, TeamRoster, and real files."""

    def generate_structured(
        self,
        *,
        model: str,
        system_prompt: str,
        user_prompt: str,
        schema: type[T],
    ) -> tuple[T, TokenUsage]:
        if schema is CapabilityMap:
            obj = CapabilityMap(
                project_name="calc-app",
                objective="Tiny calculator library with tests.",
                tech_stack=["Python 3.11", "pytest"],
                modules=[
                    CapabilityModule(
                        module_id="calc-core",
                        title="Calculator Core",
                        responsibility="Arithmetic operations",
                        depends_on=[],
                        contracts=["add(a, b) -> int"],
                        verify_cmd="python -c \"import src.calc as c; assert c.add(2, 3) == 5\"",
                    ),
                    CapabilityModule(
                        module_id="calc-cli",
                        title="Calculator CLI",
                        responsibility="CLI wrapper over calc-core",
                        depends_on=["calc-core"],
                        contracts=["cli.main()"],
                        verify_cmd="python -c \"import src.cli as cli; assert cli.run(4, 5) == 9\"",
                    ),
                ],
            )
            return obj, TokenUsage(input_tokens=500, output_tokens=200)  # type: ignore[return-value]

        if schema is ProjectGraph:
            obj = ProjectGraph(
                project_name="calc-app",
                nodes=[
                    GraphNode(
                        id="bones-init",
                        title="Scaffold src package",
                        layer=GraphLayer.BONES,
                        module_id="calc-core",
                        description="Create src/__init__.py",
                        depends_on=[],
                        assigned_role="py-dev",
                        artifact_paths=["src/__init__.py"],
                        verify_cmd="python -c \"import src\"",
                        acceptance_criteria=[
                            AcceptanceCriterion(
                                id="AC-1",
                                statement="src package imports cleanly",
                                check="python -c \"import src\"",
                            )
                        ],
                    ),
                    GraphNode(
                        id="meat-core",
                        title="Implement calc add",
                        layer=GraphLayer.MEAT,
                        module_id="calc-core",
                        description="Implement src/calc.py with add(a, b)",
                        depends_on=["bones-init"],
                        assigned_role="py-dev",
                        artifact_paths=["src/calc.py"],
                        verify_cmd="python -c \"import src.calc as c; assert c.add(2, 3) == 5\"",
                        acceptance_criteria=[
                            AcceptanceCriterion(
                                id="AC-1",
                                statement="add(2, 3) returns 5",
                                check="python -c \"import src.calc as c; assert c.add(2, 3) == 5\"",
                            )
                        ],
                    ),
                    GraphNode(
                        id="meat-cli",
                        title="Implement calc CLI",
                        layer=GraphLayer.MEAT,
                        module_id="calc-cli",
                        description="Implement src/cli.py calling src.calc.add",
                        depends_on=["meat-core"],
                        assigned_role="py-dev",
                        artifact_paths=["src/cli.py"],
                        verify_cmd="python -c \"import src.cli as cli; assert cli.run(4, 5) == 9\"",
                        acceptance_criteria=[
                            AcceptanceCriterion(
                                id="AC-1",
                                statement="cli.run(4, 5) returns 9",
                                check="python -c \"import src.cli as cli; assert cli.run(4, 5) == 9\"",
                            )
                        ],
                    ),
                ],
            )
            return obj, TokenUsage(input_tokens=600, output_tokens=300)  # type: ignore[return-value]

        if schema is TeamRoster:
            obj = TeamRoster(
                generated_from_spec_sha="mocksha",
                roles=[
                    DynamicRoleDef(
                        role_id="py-dev",
                        title="Python Developer",
                        model=model,
                        count=2,
                        assigned_modules=["calc-core", "calc-cli"],
                        assigned_nodes=["bones-init", "meat-core", "meat-cli"],
                        allowed_paths=["src/**", "tests/**"],
                        prompt_file="prompts/generated/py-dev.md",
                    ),
                    DynamicRoleDef(
                        role_id="qa-py",
                        title="Python QA",
                        model="gemini-2.5-flash",
                        count=1,
                        assigned_modules=["calc-core", "calc-cli"],
                        allowed_paths=["tests/**"],
                        prompt_file="prompts/generated/qa-py.md",
                        is_qa=True,
                    ),
                ],
            )
            return obj, TokenUsage(input_tokens=400, output_tokens=150)  # type: ignore[return-value]

        raise AssertionError(f"Unexpected schema {schema}")

    def generate_text(
        self,
        *,
        model: str,
        system_prompt: str,
        user_prompt: str,
    ) -> tuple[str, TokenUsage]:
        md = (
            "# Spec: Module\n\n"
            "## Objective\nProvide reliable arithmetic.\n\n"
            "## Contracts & Tech Stack\nPython 3.11.\n\n"
            "## Commands\npython -m pytest\n\n"
            "## Project Structure\nsrc/\n\n"
            "## Testing Strategy\nUnit tests.\n\n"
            "## Boundaries\n- Always: test\n- Ask first: deps\n- Never: secrets\n\n"
            "## Success Criteria\n- **AC-1** Works. Check: `python -c \"pass\"`\n"
        )
        return md, TokenUsage(input_tokens=200, output_tokens=100)

    def run_agent_with_tools(
        self,
        *,
        model: str,
        system_prompt: str,
        user_prompt: str,
        sandbox: ToolSandbox,
        max_steps: int = 20,
    ) -> AgentRunResult:
        if "Verify command" in user_prompt:
            return AgentRunResult(
                summary="QA diagnostics completed.",
                tokens=TokenUsage(input_tokens=100, output_tokens=40),
                steps_used=1,
                tool_calls_log=[],
            )
        if "Assigned Graph Node: `bones-init`" in user_prompt:
            sandbox.write_file("src/__init__.py", "\"\"\"calc package.\"\"\"\n")
        elif "Assigned Graph Node: `meat-core`" in user_prompt:
            sandbox.write_file("src/calc.py", "def add(a: int, b: int) -> int:\n    return a + b\n")
        elif "Assigned Graph Node: `meat-cli`" in user_prompt:
            sandbox.write_file(
                "src/cli.py",
                "from src.calc import add\n\ndef run(a: int, b: int) -> int:\n    return add(a, b)\n",
            )
        return AgentRunResult(
            summary="Implemented requested module artifact.",
            tokens=TokenUsage(input_tokens=300, output_tokens=120),
            steps_used=2,
            tool_calls_log=["write_file(...)"],
        )


class MockClaudeJudge:
    """Deterministic Claude Judge mock enforcing strict isolation & retry -> approve flow."""

    def __init__(self) -> None:
        self.judge_calls: list[dict[str, Any]] = []

    def audit_specification(self, **kwargs: Any) -> tuple[JudgeVerdict, TokenUsage]:
        return (
            JudgeVerdict(
                verdict=VerdictType.APPROVE,
                score=95,
                summary="Specs satisfy all 7 sections.",
                criteria_results=[CriterionResult(id="SPEC", passed=True, evidence="All sections present")],
                verifier_engine="claude_spec_auditor",
                model=kwargs["model"],
            ),
            TokenUsage(input_tokens=300, output_tokens=80),
        )

    def audit_team_roster(self, **kwargs: Any) -> tuple[JudgeVerdict, TokenUsage]:
        return (
            JudgeVerdict(
                verdict=VerdictType.APPROVE,
                score=94,
                summary="Dynamic roster covers all DAG nodes within limits.",
                criteria_results=[CriterionResult(id="ROSTER", passed=True, evidence="Full coverage")],
                verifier_engine="claude_roster_auditor",
                model=kwargs["model"],
            ),
            TokenUsage(input_tokens=250, output_tokens=70),
        )

    def judge_node(self, **kwargs: Any) -> tuple[JudgeVerdict, TokenUsage]:
        assert_isolated_context(kwargs)
        self.judge_calls.append(kwargs)
        node: GraphNode = kwargs["node"]
        attempt: int = kwargs["attempt"]

        # Force CHANGES_REQUESTED on meat-core attempt 1 to test Judge -> Retry -> Approve loop!
        if node.id == "meat-core" and attempt == 1:
            return (
                JudgeVerdict(
                    verdict=VerdictType.CHANGES_REQUESTED,
                    score=65,
                    summary="Needs docstring on add().",
                    criteria_results=[
                        CriterionResult(id="AC-1", passed=False, evidence="Missing docstring")
                    ],
                    blocking_issues=["Add docstring to add()."],
                    verifier_engine="claude_direct",
                    model=kwargs["model"],
                    attempt=attempt,
                ),
                TokenUsage(input_tokens=400, output_tokens=90),
            )

        return (
            JudgeVerdict(
                verdict=VerdictType.APPROVE,
                score=93,
                summary=f"Node {node.id} verified cleanly.",
                criteria_results=[
                    CriterionResult(id=ac.id, passed=True, evidence="QA command exited 0")
                    for ac in node.acceptance_criteria
                ],
                verifier_engine="claude_direct",
                model=kwargs["model"],
                attempt=attempt,
            ),
            TokenUsage(input_tokens=380, output_tokens=85),
        )


def _init_git_repo(repo: Path) -> None:
    subprocess.run(["git", "init", "-b", "main"], cwd=str(repo), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=str(repo), check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(repo), check=True)
    (repo / "README.md").write_text("# test", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=str(repo), check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=str(repo), check=True, capture_output=True)


@pytest.mark.asyncio
async def test_full_soul_bones_meat_with_400k_rollover_and_state_sync(tmp_path: Path) -> None:
    _init_git_repo(tmp_path)

    # Configure small drain threshold to deterministically trigger rollover after Window #1 dispatch
    cfg = PipelineConfig()
    cfg.orchestrator_context.soft_drain_tokens = 2000
    cfg.orchestrator_context.hard_cap_tokens = 4000
    cfg.verification.verifier_mode = "claude_direct"  # test direct isolated Claude path cleanly

    store = StateStore(tmp_path / ".pipeline-state")
    gemini = MockGeminiClient()
    judge = MockClaudeJudge()

    # 1. Soul phase
    cap_map, spec_paths, spec_verdict = run_spec_phase(
        idea="Tiny calculator app",
        repo_dir=tmp_path,
        config=cfg,
        gemini=gemini,
        judge=judge,
        state_store=store,
    )
    assert spec_verdict.verdict == VerdictType.APPROVE
    assert (tmp_path / "specs" / "CAPABILITY_MAP.yaml").exists()
    assert (tmp_path / ".zeroshot" / "plans" / "spec-calc-core.md").exists()
    assert store.load_state().spec_approved is False  # type: ignore[union-attr]

    # 2. Human approval + Bones phase
    approve_spec(store)
    graph, roster, roster_verdict = run_bones_phase(
        repo_dir=tmp_path,
        config=cfg,
        gemini=gemini,
        judge=judge,
        state_store=store,
    )
    assert roster_verdict.verdict == VerdictType.APPROVE
    assert (tmp_path / "graph" / "PROJECT_GRAPH.yaml").exists()
    assert (tmp_path / "specs" / "TEAM_ROSTER.yaml").exists()
    assert (tmp_path / ".zeroshot" / "graph.json").exists()
    assert (tmp_path / ".zeroshot" / "runtime.json").exists()

    # Commit bones scaffold so git worktrees inherit clean base
    subprocess.run(["git", "add", "specs", "graph", "prompts", ".zeroshot"], cwd=str(tmp_path), check=True)
    subprocess.run(["git", "commit", "-m", "chore: soul & bones"], cwd=str(repo := tmp_path), check=True, capture_output=True)

    # 3. Meat phase: Window #1 dispatches bones-init and crosses drain threshold -> ROLLOVER_REQUIRED
    verifier = ZeroshotVerifierAdapter(
        verification_cfg=cfg.verification,
        claude_judge=judge,
        judge_model=cfg.models.judge,
        judge_system_prompt="Verify node",
        repo_dir=repo,
    )
    runner = MinnowRunner(
        repo_dir=repo,
        config=cfg,
        gemini=gemini,
        verifier=verifier,
        state_store=store,
        use_git_worktree=False,
        push_to_remote=False,
    )
    elephant = ElephantOrchestrator(config=cfg, state_store=store, minnow_runner=runner)

    res1 = await elephant.run_window(max_minutes=5, elephant_tokens_per_dispatch=2100)
    assert res1.status == "ROLLOVER_REQUIRED"
    assert res1.window_index == 1
    assert res1.handoff is not None
    assert res1.handoff.next_window_index == 2
    assert store.handoff_file.exists()

    # Window #2 resumes from handoff with fresh clean context (with normal 400k cap)
    cfg.orchestrator_context.soft_drain_tokens = 360000
    cfg.orchestrator_context.hard_cap_tokens = 400000
    res2 = await elephant.run_window(max_minutes=5, elephant_tokens_per_dispatch=1200)
    assert res2.status == "COMPLETED"
    assert res2.window_index == 2
    assert all(rt.status == NodeStatus.DONE for rt in res2.state.nodes.values())

    # Verify Judge retried meat-core (attempt 1 -> CHANGES_REQUESTED, attempt 2 -> APPROVE)
    meat_core_reviews = store.list_reviews("meat-core")
    assert [r.verdict for r in meat_core_reviews] == [
        VerdictType.CHANGES_REQUESTED,
        VerdictType.APPROVE,
    ]
    # Verify Judge isolation was never violated
    for call in judge.judge_calls:
        assert "worker_thoughts" not in call
        assert "gemini_transcript" not in call

    # 4. Verify orphan pipeline-state branch sync without disturbing main
    committed = sync_to_state_branch(repo, store, state_branch="pipeline-state", push=False)
    assert committed is True
    cur_branch = subprocess.run(
        ["git", "rev-parse", "--abbrev-ref", "HEAD"],
        cwd=str(repo),
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    assert cur_branch == "main"

    state_show = subprocess.run(
        ["git", "show", "pipeline-state:state.json"],
        cwd=str(repo),
        capture_output=True,
        text=True,
        check=True,
    )
    assert "calc-app" in state_show.stdout
