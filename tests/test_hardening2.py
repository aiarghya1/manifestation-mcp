"""Regression tests for the second review round (findings 1-10)."""

import pytest

from manifestation_mcp.agents import planner_agent, reviewer_agent
from manifestation_mcp.llm import AgentRunResult, FakeLLMClient, spec_to_options_kwargs
from manifestation_mcp.phases import discovery, execute, plan, spec
from manifestation_mcp.phases.verify import TddResult
from manifestation_mcp.state import Phase, Project, SpecChunk, Task, TaskStatus


async def _verify_ok(cmd, cwd):
    return TddResult(True, True)


# 1 — read-only agents actually restrict tools via disallowed_tools
@pytest.mark.parametrize("factory", [reviewer_agent, planner_agent])
def test_readonly_agents_disallow_mutating_tools(factory):
    agent = factory("")
    assert set(agent.disallowed_tools) >= {"Bash", "Write", "Edit"}
    kwargs = spec_to_options_kwargs(agent, cwd="/tmp")
    assert "Bash" in kwargs["disallowed_tools"]


# 2 — evidence gate rejects reordered / green-only / sentence-mention
@pytest.mark.parametrize(
    "text,expected",
    [
        ("RED:\n1 failed\nGREEN:\n1 passed", True),
        ("GREEN:\npassed\nRED:\nnever ran", False),  # reversed
        ("No RED: evidence and no GREEN: evidence", False),  # inline mention
        ("GREEN:\nall pass", False),  # green only
        ("RED:\n\nGREEN:\n1 passed", False),  # empty red body
    ],
)
def test_evidence_gate(text, expected):
    assert execute._has_red_green_evidence(text) is expected


# 9 — verdict must be the whole line
def test_verdict_rejects_trailing_text():
    assert execute._parse_verdict("VERDICT: PASS, but the tests failed")[0] is False
    assert execute._parse_verdict("VERDICT: PASS")[0] is True


# 5 — plan validation rejects "skip tests"
@pytest.mark.asyncio
async def test_plan_rejects_skip_tests(tmp_path):
    p = Project(id="p", brief="b", repo_path=tmp_path)
    p.phase = Phase.PLAN
    p.spec_markdown = "## x\n\ny"
    llm = FakeLLMClient(
        agent_results=[AgentRunResult(True, "## Task 1: build\nSkip tests entirely and write code.")]
    )
    with pytest.raises(plan.PlanError):
        await plan.make_plan(p, llm)


# 6 — a single oversized paragraph is hard-split; empty revision rejected
def test_single_oversized_paragraph_is_split():
    body = "x" * 2500  # no whitespace, no blank lines
    chunks = spec._split_body("Big", body)
    assert len(chunks) > 1
    assert all(len(c.body) <= spec.MAX_CHUNK_CHARS for c in chunks)


@pytest.mark.asyncio
async def test_empty_revision_rejected(tmp_path):
    p = Project(id="p", brief="b", repo_path=tmp_path)
    p.phase = Phase.SPEC
    p.spec_chunks = [SpecChunk(id="c1", heading="Overview", body="old")]
    with pytest.raises(spec.SpecError):
        await spec.review_spec_chunk(p, "revise", "fix", FakeLLMClient(completions=[""]))


# 8 — discovery cannot advance on empty / mismatched answers
@pytest.mark.asyncio
async def test_discovery_rejects_empty_and_mismatched_answers(tmp_path):
    p = Project(id="p", brief="b", repo_path=tmp_path)
    await discovery.start_discovery(p, FakeLLMClient(completions=["1. Who?\n2. What?"]))
    with pytest.raises(discovery.DiscoveryError):
        await discovery.record_answers_and_decide(p, [], FakeLLMClient())  # zero
    with pytest.raises(discovery.DiscoveryError):
        await discovery.record_answers_and_decide(p, ["only one"], FakeLLMClient())  # wrong count
    with pytest.raises(discovery.DiscoveryError):
        await discovery.record_answers_and_decide(p, ["ok", "  "], FakeLLMClient())  # blank
    assert p.phase is Phase.DISCOVERY


# 7 — reset_task guarded to BLOCKED-in-EXECUTE
def test_reset_task_rejects_done_project(tmp_path):
    p = Project(id="p", brief="b", repo_path=tmp_path)
    p.phase = Phase.DONE
    p.tasks = [Task(id="t1", title="t", description="d", status=TaskStatus.DONE)]
    with pytest.raises(ValueError):
        execute.reset_task(p, "t1")


def test_reset_task_rejects_non_blocked(tmp_path):
    p = Project(id="p", brief="b", repo_path=tmp_path)
    p.phase = Phase.EXECUTE
    p.tasks = [Task(id="t1", title="t", description="d", status=TaskStatus.PENDING)]
    with pytest.raises(ValueError):
        execute.reset_task(p, "t1")


# 3 — implementer output is checkpointed before the reviewer runs
@pytest.mark.asyncio
async def test_implementer_checkpointed_before_review(tmp_path):
    p = Project(id="p", brief="b", repo_path=tmp_path)
    p.phase = Phase.EXECUTE
    p.tasks = [Task(id="t1", title="t", description="d")]
    impl = AgentRunResult(True, "did the work")
    llm = FakeLLMClient(agent_results=[impl, AgentRunResult(True, "VERDICT: PASS")])

    reviewer_outputs_at_checkpoint = []

    def cp():
        if p.tasks[0].attempt_logs:
            reviewer_outputs_at_checkpoint.append(p.tasks[0].attempt_logs[-1].reviewer_output)

    await execute.run(p, llm, "", verifier=_verify_ok, checkpoint=cp)
    # the first log snapshot (right after the implementer) had no reviewer output yet
    assert reviewer_outputs_at_checkpoint[0] == ""
    assert p.tasks[0].attempt_logs[-1].reviewer_output != ""


# 10 — a run is bounded even with no explicit budget
@pytest.mark.asyncio
async def test_default_agent_call_budget_applies(tmp_path, monkeypatch):
    monkeypatch.setattr(execute, "DEFAULT_MAX_AGENT_CALLS", 2)
    p = Project(id="p", brief="b", repo_path=tmp_path)
    p.phase = Phase.EXECUTE
    p.tasks = [Task(id=f"t{i}", title=f"t{i}", description="d") for i in (1, 2)]
    ok = AgentRunResult(True, "did the work")
    llm = FakeLLMClient(agent_results=[ok, AgentRunResult(True, "VERDICT: PASS")] * 2)
    report = await execute.run(p, llm, "", verifier=_verify_ok)  # no max_agent_calls passed
    assert report.paused is True
    assert p.tasks[0].status is TaskStatus.DONE
    assert p.tasks[1].status is TaskStatus.PENDING
