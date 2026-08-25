"""M9: opt-in live smoke. Confirms the real Claude Agent SDK wiring works.

Skipped unless MANIFESTATION_LIVE=1 (needs the Claude Code CLI on PATH and valid
credentials). This is the only test that touches the network.
"""

import os

import pytest

live = pytest.mark.skipif(
    not os.environ.get("MANIFESTATION_LIVE"),
    reason="set MANIFESTATION_LIVE=1 (and have Claude credentials) to run",
)


@live
@pytest.mark.asyncio
async def test_agent_sdk_completion_reaches_claude():
    from manifestation_mcp.llm import AgentSDKClient

    client = AgentSDKClient()
    out = await client.complete(
        system="You are terse. Reply with a single word.",
        prompt="Reply with the word READY and nothing else.",
    )
    assert out.strip()
    assert "READY" in out.upper()
