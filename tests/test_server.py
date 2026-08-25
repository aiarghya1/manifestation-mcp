"""M7 + hardening: server wiring driven through the server's own dispatch."""

import json

import pytest

from manifestation_mcp.llm import AgentRunResult, FakeLLMClient
from manifestation_mcp.phases.verify import TddResult
from manifestation_mcp.server import build_server
from manifestation_mcp.state import Phase, Store


SPEC_MD = "## Overview\n\nShorten URLs.\n\n## API\n\nPOST /shorten.\n"
PLAN_MD = "## Task 1: encode\nWrite a failing test then implement encode.\nTest command: pytest\n"
IMPL_OK = AgentRunResult(success=True, output="did the work")
REVIEW_OK = AgentRunResult(success=True, output="VERDICT: PASS")


async def verify_ok(cmd, cwd):
    return TddResult(True, True)


def result_payload(call_result):
    sc = getattr(call_result, "structuredContent", None) or getattr(
        call_result, "structured_content", None
    )
    if sc is not None:
        return sc
    return json.loads(call_result.content[0].text)


@pytest.fixture
def server_and_repo(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    store = Store(registry_root=tmp_path / "registry")
    llm = FakeLLMClient(
        completions=[
            "1. Who for?\n2. Core outcome?",  # discovery questions
            "DECISION: ADVANCE",  # advance to spec
            SPEC_MD,  # spec draft
        ],
        agent_results=[
            AgentRunResult(success=True, output=PLAN_MD),  # planner
            IMPL_OK,  # implementer
            REVIEW_OK,  # reviewer
        ],
    )
    return build_server(store=store, llm=llm, verifier=verify_ok), repo, store


@pytest.mark.asyncio
async def test_tools_present(server_and_repo):
    server, _, _ = server_and_repo
    names = {t.name for t in await server.list_tools()}
    assert {"start_project", "submit_answers", "make_plan", "approve_plan", "run", "reset_task", "status"} <= names


@pytest.mark.asyncio
async def test_full_loop_discovery_to_done(server_and_repo):
    server, repo, store = server_and_repo

    started = result_payload(
        await server.call_tool("start_project", {"brief": "url shortener", "repo_path": str(repo)})
    )
    pid = started["project_id"]

    answered = result_payload(
        await server.call_tool("submit_answers", {"project_id": pid, "answers": ["devs", "fast"]})
    )
    assert answered["phase"] == "spec"

    await server.call_tool("next_spec_chunk", {"project_id": pid})
    await server.call_tool("review_spec_chunk", {"project_id": pid, "decision": "approve"})
    r2 = result_payload(
        await server.call_tool("review_spec_chunk", {"project_id": pid, "decision": "approve"})
    )
    assert r2["phase"] == "plan"
    assert (repo / ".manifestation" / pid / "spec.md").exists()

    planned = result_payload(await server.call_tool("make_plan", {"project_id": pid}))
    assert planned["phase"] == "plan"  # NOT execute — approval required
    assert planned["plan_approved"] is False
    assert planned["tasks"][0]["description"]  # full body returned (finding #6)

    approved = result_payload(await server.call_tool("approve_plan", {"project_id": pid}))
    assert approved["phase"] == "execute"

    ran = result_payload(await server.call_tool("run", {"project_id": pid}))
    assert ran["done"] is True
    assert "agent_calls" in ran and "cost_usd" in ran

    status = result_payload(await server.call_tool("status", {"project_id": pid}))
    assert status["phase"] == "done"
    assert store.load(pid).phase is Phase.DONE


@pytest.mark.asyncio
async def test_start_project_rejects_missing_repo(server_and_repo):
    # finding #13: non-existent repo path is rejected
    server, _, _ = server_and_repo
    with pytest.raises(Exception):
        await server.call_tool(
            "start_project", {"brief": "x", "repo_path": "/no/such/dir/xyz"}
        )


@pytest.mark.asyncio
async def test_run_before_approval_errors(server_and_repo):
    # finding #6: execution can't be started without an approved plan
    server, repo, _ = server_and_repo
    started = result_payload(
        await server.call_tool("start_project", {"brief": "x", "repo_path": str(repo)})
    )
    pid = started["project_id"]
    await server.call_tool("submit_answers", {"project_id": pid, "answers": ["a", "b"]})
    await server.call_tool("next_spec_chunk", {"project_id": pid})
    await server.call_tool("review_spec_chunk", {"project_id": pid, "decision": "approve"})
    await server.call_tool("review_spec_chunk", {"project_id": pid, "decision": "approve"})
    await server.call_tool("make_plan", {"project_id": pid})
    with pytest.raises(Exception):
        await server.call_tool("run", {"project_id": pid})  # not approved -> phase PLAN


@pytest.mark.asyncio
async def test_manifestation_prompt_registered(server_and_repo):
    server, _, _ = server_and_repo
    names = {p.name for p in await server.list_prompts()}
    assert "manifestation" in names
