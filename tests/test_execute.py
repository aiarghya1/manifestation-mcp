"""M6 + hardening: the subagent-driven execute loop and its gates."""

import pytest

from manifestation_mcp.llm import AgentRunResult, FakeLLMClient
from manifestation_mcp.phases import execute
from manifestation_mcp.phases.verify import TddResult
from manifestation_mcp.state import AttemptLog, Phase, Project, Task, TaskStatus


def make_project(tmp_path, n_tasks=1) -> Project:
    p = Project(id="p1", brief="b", repo_path=tmp_path)
    p.phase = Phase.EXECUTE
    p.tasks = [
        Task(id=f"t{i}", title=f"task {i}", description="do it", test_command="pytest")
        for i in range(1, n_tasks + 1)
    ]
    return p


# server-side TDD verifiers (injected so tests don't need real git)
async def verify_ok(cmd, cwd):
    return TddResult(True, True, "verified")


async def verify_not_green(cmd, cwd):
    return TddResult(False, False, "green failed")


async def verify_red_missing(cmd, cwd):
    return TddResult(True, False, "no failing test preceded code")


def impl_ok(cost=None):
    return AgentRunResult(success=True, output="implemented", cost_usd=cost)


def review(verdict, findings="", success=True, cost=None):
    body = f"VERDICT: {verdict}" + (f"\n{findings}" if findings else "")
    return AgentRunResult(success=success, output=body, cost_usd=cost)


# ---- strict verdict parsing (finding #3/#9) ---------------------------------

@pytest.mark.parametrize(
    "text,expected",
    [
        ("VERDICT: PASS", True),
        ("VERDICT: FAIL", False),
        ("VERDICT: BYPASS", False),
        ("VERDICT: PASSIVE", False),
        ("VERDICT: PASS, but the tests failed", False),
        ("no verdict here", False),
    ],
)
def test_parse_verdict_strict(text, expected):
    assert execute._parse_verdict(text)[0] is expected


# ---- gates -------------------------------------------------------------------

@pytest.mark.asyncio
async def test_single_task_passes(tmp_path):
    p = make_project(tmp_path, 1)
    llm = FakeLLMClient(agent_results=[impl_ok(), review("PASS")])
    report = await execute.run(p, llm, "", verifier=verify_ok)
    assert report.done is True
    assert p.tasks[0].status is TaskStatus.DONE


@pytest.mark.asyncio
async def test_fabricated_green_is_caught_by_server(tmp_path):
    # reviewer says PASS but the server's own test run fails -> blocked
    p = make_project(tmp_path, 1)
    llm = FakeLLMClient(agent_results=[impl_ok(), review("PASS")] * 3)
    report = await execute.run(p, llm, "", verifier=verify_not_green, max_attempts=3)
    assert report.paused is True
    assert p.tasks[0].status is TaskStatus.BLOCKED


@pytest.mark.asyncio
async def test_missing_red_is_caught_by_server(tmp_path):
    # green verified but no real failing test preceded it -> blocked
    p = make_project(tmp_path, 1)
    llm = FakeLLMClient(agent_results=[impl_ok(), review("PASS")] * 3)
    report = await execute.run(p, llm, "", verifier=verify_red_missing, max_attempts=3)
    assert p.tasks[0].status is TaskStatus.BLOCKED


@pytest.mark.asyncio
async def test_pass_with_findings_is_contradiction(tmp_path):
    # finding #4: PASS followed by findings must not complete the task
    p = make_project(tmp_path, 1)
    llm = FakeLLMClient(agent_results=[impl_ok(), review("PASS", "- critical bug")] * 3)
    report = await execute.run(p, llm, "", verifier=verify_ok, max_attempts=3)
    assert p.tasks[0].status is TaskStatus.BLOCKED
    assert any("contradict" in f for f in p.tasks[0].review_findings)


@pytest.mark.asyncio
async def test_reviewer_run_failure_blocks(tmp_path):
    p = make_project(tmp_path, 1)
    llm = FakeLLMClient(agent_results=[impl_ok(), review("PASS", success=False)] * 3)
    report = await execute.run(p, llm, "", verifier=verify_ok, max_attempts=3)
    assert p.tasks[0].status is TaskStatus.BLOCKED


@pytest.mark.asyncio
async def test_retries_then_passes(tmp_path):
    p = make_project(tmp_path, 1)
    llm = FakeLLMClient(
        agent_results=[impl_ok(), review("FAIL", "- missing edge"), impl_ok(), review("PASS")]
    )
    report = await execute.run(p, llm, "", verifier=verify_ok)
    assert report.done is True
    assert p.tasks[0].attempts == 2
    assert len(p.tasks[0].attempt_logs) == 2


@pytest.mark.asyncio
async def test_blocks_after_max_attempts(tmp_path):
    p = make_project(tmp_path, 1)
    llm = FakeLLMClient(agent_results=[impl_ok(), review("FAIL", "- nope")] * 3)
    report = await execute.run(p, llm, "", verifier=verify_ok, max_attempts=3)
    assert report.blocked == "t1"
    assert p.tasks[0].status is TaskStatus.BLOCKED


# ---- crash recovery: resume at review (finding #3) --------------------------

@pytest.mark.asyncio
async def test_resume_reviews_without_rerunning_implementer(tmp_path):
    p = make_project(tmp_path, 1)
    # simulate a crash: implementer ran (log present) but review never finished
    p.tasks[0].attempts = 1
    p.tasks[0].status = TaskStatus.IN_PROGRESS
    p.tasks[0].attempt_logs = [
        AttemptLog(attempt=1, passed=False, implementer_output="prior work", reviewer_output="")
    ]
    llm = FakeLLMClient(agent_results=[review("PASS")])  # ONLY a reviewer result available
    report = await execute.run(p, llm, "", verifier=verify_ok)
    assert report.done is True
    # the implementer was never invoked on resume
    assert all(name != "implementer" for kind, name, *_ in llm.calls if kind == "run_agent")


# ---- blocked handling + reset -----------------------------------------------

@pytest.mark.asyncio
async def test_blocked_task_is_not_reprocessed(tmp_path):
    p = make_project(tmp_path, 1)
    p.tasks[0].status = TaskStatus.BLOCKED
    p.tasks[0].attempts = 3
    llm = FakeLLMClient(agent_results=[impl_ok(), review("PASS")])
    report = await execute.run(p, llm, "", verifier=verify_ok)
    assert report.blocked == "t1"
    assert report.agent_calls == 0


def test_reset_task_unblocks(tmp_path):
    p = make_project(tmp_path, 1)
    p.tasks[0].status = TaskStatus.BLOCKED
    p.tasks[0].attempts = 3
    execute.reset_task(p, "t1")
    assert p.tasks[0].status is TaskStatus.PENDING
    assert p.tasks[0].attempts == 0


# ---- budget, cost, checkpoint, until ----------------------------------------

@pytest.mark.asyncio
async def test_budget_stops_run(tmp_path):
    p = make_project(tmp_path, 2)
    llm = FakeLLMClient(agent_results=[impl_ok(), review("PASS")] * 2)
    report = await execute.run(p, llm, "", verifier=verify_ok, max_agent_calls=1)
    assert report.paused is True
    assert report.agent_calls == 0


@pytest.mark.asyncio
async def test_cost_budget_stops_run(tmp_path):
    p = make_project(tmp_path, 2)
    llm = FakeLLMClient(
        agent_results=[impl_ok(cost=0.5), review("PASS", cost=0.5), impl_ok(cost=0.5), review("PASS", cost=0.5)]
    )
    report = await execute.run(p, llm, "", verifier=verify_ok, max_budget_usd=0.5)
    # first task completes (cost 1.0), then the cost budget stops the second
    assert report.paused is True
    assert p.tasks[1].status is TaskStatus.PENDING


@pytest.mark.asyncio
async def test_cost_is_summed(tmp_path):
    p = make_project(tmp_path, 1)
    llm = FakeLLMClient(agent_results=[impl_ok(cost=0.02), review("PASS", cost=0.01)])
    report = await execute.run(p, llm, "", verifier=verify_ok)
    assert report.cost_usd == pytest.approx(0.03)


@pytest.mark.asyncio
async def test_checkpoint_called_during_run(tmp_path):
    p = make_project(tmp_path, 1)
    llm = FakeLLMClient(agent_results=[impl_ok(), review("PASS")])
    saves = []
    await execute.run(p, llm, "", verifier=verify_ok, checkpoint=lambda: saves.append(1))
    assert len(saves) >= 2


@pytest.mark.asyncio
async def test_until_stops_after_n_tasks(tmp_path):
    p = make_project(tmp_path, 2)
    llm = FakeLLMClient(agent_results=[impl_ok(), review("PASS"), impl_ok(), review("PASS")])
    report = await execute.run(p, llm, "", verifier=verify_ok, until=1)
    assert report.done is False
    assert p.tasks[0].status is TaskStatus.DONE
    assert p.tasks[1].status is TaskStatus.PENDING
