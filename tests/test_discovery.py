"""M3: discovery phase — question generation, answer capture, advance decision."""

import pytest

from manifestation_mcp.llm import FakeLLMClient
from manifestation_mcp.phases import discovery
from manifestation_mcp.state import Phase, Project
from pathlib import Path


def make_project(tmp_path) -> Project:
    return Project(id="p1", brief="build a URL shortener", repo_path=tmp_path)


def test_parse_questions_strips_bullets_and_numbers():
    text = "1. Who is it for?\n- What is the core outcome?\n* Any constraints?\n\n"
    qs = discovery._parse_questions(text)
    assert qs == ["Who is it for?", "What is the core outcome?", "Any constraints?"]


def test_parse_decision_reads_advance():
    assert discovery._parse_decision("DECISION: ADVANCE\n")[0] == "advance"


def test_parse_decision_does_not_advance_on_negation():
    # finding #10: substring 'advance' must not trigger advancement
    assert discovery._parse_decision("DECISION: DO NOT ADVANCE")[0] == "more"
    assert discovery._parse_decision("DECISION: MORE, do not advance")[0] == "more"


def test_parse_decision_reads_more_with_followups():
    decision, qs = discovery._parse_decision("DECISION: MORE\n1. What scale?\n2. Auth?")
    assert decision == "more"
    assert qs == ["What scale?", "Auth?"]


@pytest.mark.asyncio
async def test_start_discovery_generates_and_records_questions(tmp_path):
    p = make_project(tmp_path)
    llm = FakeLLMClient(completions=["1. Who for?\n2. Core outcome?"])
    qs = await discovery.start_discovery(p, llm)
    assert qs == ["Who for?", "Core outcome?"]
    assert len(p.discovery_rounds) == 1
    assert p.discovery_rounds[0].answers is None


@pytest.mark.asyncio
async def test_answers_then_advance_moves_to_spec(tmp_path):
    p = make_project(tmp_path)
    llm = FakeLLMClient(
        completions=["1. Who for?", "DECISION: ADVANCE"],
    )
    await discovery.start_discovery(p, llm)
    result = await discovery.record_answers_and_decide(p, ["developers"], llm)
    assert result.advanced is True
    assert p.phase is Phase.SPEC
    assert p.discovery_rounds[0].answers == ["developers"]


@pytest.mark.asyncio
async def test_answers_then_more_stays_in_discovery_with_followups(tmp_path):
    p = make_project(tmp_path)
    llm = FakeLLMClient(
        completions=["1. Who for?", "DECISION: MORE\n1. What scale?"],
    )
    await discovery.start_discovery(p, llm)
    result = await discovery.record_answers_and_decide(p, ["devs"], llm)
    assert result.advanced is False
    assert result.questions == ["What scale?"]
    assert p.phase is Phase.DISCOVERY
    assert len(p.discovery_rounds) == 2  # a new unanswered round was queued


@pytest.mark.asyncio
async def test_answers_without_pending_round_raises(tmp_path):
    p = make_project(tmp_path)
    with pytest.raises(discovery.DiscoveryError):
        await discovery.record_answers_and_decide(p, ["x"], FakeLLMClient())


@pytest.mark.asyncio
async def test_empty_questions_output_raises(tmp_path):
    # finding #15: malformed/empty model output must not create an empty round
    p = make_project(tmp_path)
    with pytest.raises(discovery.DiscoveryError):
        await discovery.start_discovery(p, FakeLLMClient(completions=["   \n  "]))
    assert p.discovery_rounds == []
