"""M2: the injectable LLM seam and the agent presets.

Unit tests never touch the network: they use FakeLLMClient. The real
AgentSDKClient is only smoke-tested live (opt-in), but its pure config
translation is checked here.
"""

import pytest

from manifestation_mcp.agents import AgentSpec, implementer_agent, reviewer_agent
from manifestation_mcp.llm import AgentRunResult, FakeLLMClient


@pytest.mark.asyncio
async def test_fake_completion_is_scripted_and_recorded():
    fake = FakeLLMClient(completions=["hello world"])
    out = await fake.complete(system="sys", prompt="p")
    assert out == "hello world"
    assert fake.calls[0][0] == "complete"


@pytest.mark.asyncio
async def test_fake_run_agent_is_scripted_and_recorded():
    result = AgentRunResult(success=False, output="nope", findings=["missing test"])
    fake = FakeLLMClient(agent_results=[result])
    spec = implementer_agent(skills_text="")
    out = await fake.run_agent(spec, task="do it", cwd=".")
    assert out.success is False
    assert out.findings == ["missing test"]
    assert fake.calls[0][0] == "run_agent"


def test_implementer_can_write_and_injects_skills():
    spec = implementer_agent(skills_text="SKILL: always test first")
    assert isinstance(spec, AgentSpec)
    assert "Write" in spec.tools and "Edit" in spec.tools
    assert "SKILL: always test first" in spec.system_prompt


def test_reviewer_is_read_only():
    spec = reviewer_agent(skills_text="SKILL: be skeptical")
    # Truly read-only: no Write/Edit AND no Bash (finding #2 — Bash = arbitrary
    # code execution with no sandbox here).
    assert "Write" not in spec.tools
    assert "Edit" not in spec.tools
    assert "Bash" not in spec.tools
    assert "Read" in spec.tools
    assert "SKILL: be skeptical" in spec.system_prompt


def test_model_default_is_inherit_and_overridable(monkeypatch):
    from manifestation_mcp.llm import AgentSDKClient, resolve_model, spec_to_options_kwargs

    monkeypatch.delenv("MANIFESTATION_MODEL", raising=False)
    # default: inherit (no hard-coded dated model) -> None, and no `model` kwarg
    assert AgentSDKClient().model is None
    kwargs = spec_to_options_kwargs(implementer_agent(""), cwd="/tmp", model=None)
    assert "model" not in kwargs
    # env override
    monkeypatch.setenv("MANIFESTATION_MODEL", "claude-opus-5")
    assert resolve_model(None) == "claude-opus-5"
    # explicit override wins
    assert AgentSDKClient(model="claude-sonnet-5").model == "claude-sonnet-5"


def test_real_client_translates_spec_to_agent_options_config():
    # pure translation, no network: an AgentSpec becomes SDK-shaped kwargs
    from manifestation_mcp.llm import spec_to_options_kwargs

    spec = implementer_agent(skills_text="")
    kwargs = spec_to_options_kwargs(spec, cwd="/tmp/repo")
    assert kwargs["system_prompt"] == spec.system_prompt
    assert kwargs["allowed_tools"] == spec.tools
    assert kwargs["cwd"] == "/tmp/repo"
    assert kwargs["permission_mode"] == spec.permission_mode
