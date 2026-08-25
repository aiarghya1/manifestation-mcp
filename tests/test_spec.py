"""M4: spec phase — draft, chunk, per-chunk approve/revise, finalize -> PLAN."""

import pytest

from manifestation_mcp.llm import FakeLLMClient
from manifestation_mcp.phases import spec
from manifestation_mcp.state import Phase, Project


SPEC_MD = """\
# URL Shortener Spec

## Overview
A service that shortens URLs.

## API
POST /shorten returns a short code.

## Storage
Codes map to URLs in a table.
"""


def make_project(tmp_path) -> Project:
    p = Project(id="p1", brief="build a URL shortener", repo_path=tmp_path)
    p.phase = Phase.SPEC
    return p


def test_split_into_chunks_by_heading():
    chunks = spec._split_into_chunks(SPEC_MD)
    headings = [c.heading for c in chunks]
    assert headings == ["Overview", "API", "Storage"]
    assert chunks[0].body.startswith("A service")
    assert chunks[0].id == "c1"


@pytest.mark.asyncio
async def test_first_chunk_drafts_and_returns_first(tmp_path):
    p = make_project(tmp_path)
    llm = FakeLLMClient(completions=[SPEC_MD])
    view = await spec.next_spec_chunk(p, llm)
    assert view.index == 1
    assert view.total == 3
    assert view.chunk.heading == "Overview"
    assert view.complete is False


@pytest.mark.asyncio
async def test_approve_advances_to_next_chunk(tmp_path):
    p = make_project(tmp_path)
    llm = FakeLLMClient(completions=[SPEC_MD])
    await spec.next_spec_chunk(p, llm)
    result = await spec.review_spec_chunk(p, "approve", None, llm)
    assert result.finalized is False
    assert result.view.chunk.heading == "API"
    assert result.view.index == 2


@pytest.mark.asyncio
async def test_revise_records_feedback_and_redrafts_body(tmp_path):
    p = make_project(tmp_path)
    llm = FakeLLMClient(completions=[SPEC_MD, "A service that shortens long URLs safely."])
    await spec.next_spec_chunk(p, llm)
    result = await spec.review_spec_chunk(p, "revise", "mention safety", llm)
    assert result.finalized is False
    assert p.spec_chunks[0].approved is False
    assert p.spec_chunks[0].feedback == ["mention safety"]
    assert "safely" in p.spec_chunks[0].body


@pytest.mark.asyncio
async def test_approving_all_finalizes_and_advances(tmp_path):
    p = make_project(tmp_path)
    llm = FakeLLMClient(completions=[SPEC_MD])
    await spec.next_spec_chunk(p, llm)
    r1 = await spec.review_spec_chunk(p, "approve", None, llm)
    r2 = await spec.review_spec_chunk(p, "approve", None, llm)
    r3 = await spec.review_spec_chunk(p, "approve", None, llm)
    assert r3.finalized is True
    assert r3.view.complete is True
    assert p.phase is Phase.PLAN
    assert p.spec_markdown and "## Storage" in p.spec_markdown


@pytest.mark.asyncio
async def test_spec_phase_guard(tmp_path):
    p = make_project(tmp_path)
    p.phase = Phase.DISCOVERY
    with pytest.raises(spec.SpecError):
        await spec.next_spec_chunk(p, FakeLLMClient())


@pytest.mark.asyncio
async def test_empty_spec_draft_raises(tmp_path):
    # finding #14: empty output must not leave the project stuck with 0 chunks
    p = make_project(tmp_path)
    with pytest.raises(spec.SpecError):
        await spec.next_spec_chunk(p, FakeLLMClient(completions=["   "]))


def test_oversized_section_is_split_into_multiple_chunks():
    # finding #14: a giant section is broken into digestible chunks
    big = "para.\n\n" * 800  # well over MAX_CHUNK_CHARS
    md = f"## Big\n{big}"
    chunks = spec._split_into_chunks(md)
    assert len(chunks) > 1
    assert all(len(c.body) <= spec.MAX_CHUNK_CHARS for c in chunks)
    assert chunks[0].heading == "Big"
    assert "cont." in chunks[1].heading
