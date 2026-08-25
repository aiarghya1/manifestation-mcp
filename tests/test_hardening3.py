"""Regression tests for the third review round (server-side TDD, isolation, budget)."""

import pytest

from manifestation_mcp.llm import make_allowlist_guard
from manifestation_mcp.phases.verify import verify_tdd
from manifestation_mcp.runner import CommandResult, FakeCommandRunner


# ---- server-side TDD verification -------------------------------------------

def _runner(green_exit=0, red_exit=1, worktree_add_exit=0):
    def handler(cmd, cwd):
        if "worktree add" in cmd:
            return CommandResult(worktree_add_exit)
        if "worktree remove" in cmd:
            return CommandResult(0)
        # the test command: cwd tells us HEAD (repo) vs the HEAD~1 worktree
        if "verify-" in str(cwd):
            return CommandResult(red_exit)
        return CommandResult(green_exit)
    return FakeCommandRunner(handler)


@pytest.mark.asyncio
async def test_verify_requires_test_command(tmp_path):
    result = await verify_tdd(_runner(), None, tmp_path)
    assert result.verified is False


@pytest.mark.asyncio
async def test_verify_real_red_then_green(tmp_path):
    result = await verify_tdd(_runner(green_exit=0, red_exit=1), "pytest", tmp_path)
    assert result.green is True and result.red is True
    assert result.verified is True


@pytest.mark.asyncio
async def test_verify_fails_when_green_fails(tmp_path):
    result = await verify_tdd(_runner(green_exit=1), "pytest", tmp_path)
    assert result.green is False and result.verified is False


@pytest.mark.asyncio
async def test_verify_fails_when_no_real_red(tmp_path):
    # the test still passes at HEAD~1 => no failing test preceded the code
    result = await verify_tdd(_runner(green_exit=0, red_exit=0), "pytest", tmp_path)
    assert result.green is True and result.red is False


@pytest.mark.asyncio
async def test_verify_fail_closed_when_worktree_unavailable(tmp_path):
    result = await verify_tdd(_runner(worktree_add_exit=128), "pytest", tmp_path)
    assert result.green is True and result.red is False


# ---- airtight read-only isolation -------------------------------------------

@pytest.mark.asyncio
async def test_allowlist_guard_denies_unlisted_tools():
    guard = make_allowlist_guard(["Read", "Grep", "Glob"])
    assert (await guard("Read", {}, None)).behavior == "allow"
    for tool in ("Bash", "Write", "Edit", "WebFetch", "Task", "mcp__anything"):
        assert (await guard(tool, {}, None)).behavior == "deny"
