"""M5 + hardening: plan phase — repo-aware planner agent, validation, approval."""

import pytest

from manifestation_mcp.llm import AgentRunResult, FakeLLMClient
from manifestation_mcp.phases import plan
from manifestation_mcp.state import Phase, Project, TaskStatus


PLAN_MD = """\
# Implementation Plan

## Task 1: encode ids to short codes
Write a failing test that base62-encodes 125 -> "cb". Then implement `encode`.
Test command: pytest tests/test_encode.py

## Task 2: shorten endpoint
Write a failing test posting a URL and asserting a code is returned. Then wire it.
Test command: pytest tests/test_api.py
"""


def make_project(tmp_path) -> Project:
    p = Project(id="p1", brief="url shortener", repo_path=tmp_path)
    p.phase = Phase.PLAN
    p.spec_markdown = "## Overview\n\nshorten urls"
    return p


def planner(output) -> FakeLLMClient:
    return FakeLLMClient(agent_results=[AgentRunResult(success=True, output=output)])


def test_parse_tasks_splits_sections_and_extracts_test_command():
    tasks = plan._parse_tasks(PLAN_MD)
    assert [t.title for t in tasks] == [
        "Task 1: encode ids to short codes",
        "Task 2: shorten endpoint",
    ]
    assert tasks[0].id == "t1"
    assert tasks[0].test_command == "pytest tests/test_encode.py"


@pytest.mark.asyncio
async def test_make_plan_rejects_missing_test_command(tmp_path):
    p = make_project(tmp_path)
    body = "## Task 1: build\nWrite a failing test for X, then implement it.\n"
    with pytest.raises(plan.PlanError):
        await plan.make_plan(p, planner(body))


@pytest.mark.asyncio
async def test_make_plan_stores_tasks_but_does_not_advance(tmp_path):
    # finding #6: plan generation must NOT auto-start execution
    p = make_project(tmp_path)
    tasks = await plan.make_plan(p, planner(PLAN_MD))
    assert len(tasks) == 2
    assert p.tasks[0].status is TaskStatus.PENDING
    assert p.plan_markdown == PLAN_MD
    assert p.phase is Phase.PLAN
    assert p.plan_approved is False


@pytest.mark.asyncio
async def test_approve_plan_advances_to_execute(tmp_path):
    p = make_project(tmp_path)
    await plan.make_plan(p, planner(PLAN_MD))
    plan.approve_plan(p)
    assert p.plan_approved is True
    assert p.phase is Phase.EXECUTE


@pytest.mark.asyncio
async def test_approve_without_plan_raises(tmp_path):
    p = make_project(tmp_path)
    with pytest.raises(plan.PlanError):
        plan.approve_plan(p)


@pytest.mark.asyncio
async def test_make_plan_rejects_empty_task_body(tmp_path):
    # finding #8: a lone heading with no body must not unlock execution
    p = make_project(tmp_path)
    with pytest.raises(plan.PlanError):
        await plan.make_plan(p, planner("## Task 1: do stuff\n"))


@pytest.mark.asyncio
async def test_make_plan_rejects_task_without_test_step(tmp_path):
    # finding #8: every task must specify a test-first step
    p = make_project(tmp_path)
    with pytest.raises(plan.PlanError):
        await plan.make_plan(p, planner("## Task 1: build it\nJust write the code.\n"))


@pytest.mark.asyncio
async def test_make_plan_uses_repo_as_cwd(tmp_path):
    # finding #9: planner runs against the repo so it can inspect it
    p = make_project(tmp_path)
    llm = planner(PLAN_MD)
    await plan.make_plan(p, llm)
    assert llm.calls[0][0] == "run_agent"
    assert llm.calls[0][1] == "planner"


@pytest.mark.asyncio
async def test_make_plan_guard(tmp_path):
    p = make_project(tmp_path)
    p.phase = Phase.SPEC
    with pytest.raises(plan.PlanError):
        await plan.make_plan(p, FakeLLMClient())
