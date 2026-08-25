"""The injectable LLM boundary.

Everything above this module depends only on the ``LLMClient`` protocol, so the
whole state machine is unit-testable with ``FakeLLMClient`` and never makes a
network call. ``AgentSDKClient`` is the real implementation over the Claude Agent
SDK; it is only constructed for the opt-in live smoke test.

Model selection (finding #1): nothing is hard-coded to a dated model that could be
retired. The default is *inherit* — no ``model`` is passed, so the Claude Code CLI
the Agent SDK drives uses its own configured model. Override explicitly via the
``MANIFESTATION_MODEL`` env var, the constructor, or per-agent ``AgentSpec.model``.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Protocol, runtime_checkable

from .agents import AgentSpec


@dataclass
class AgentRunResult:
    success: bool
    output: str
    findings: list[str] = field(default_factory=list)
    cost_usd: float | None = None


@runtime_checkable
class LLMClient(Protocol):
    async def complete(self, system: str, prompt: str) -> str:
        """Single-shot text generation with no tools (questions, spec)."""
        ...

    async def run_agent(self, agent: AgentSpec, task: str, cwd) -> AgentRunResult:
        """Run a fresh tool-using agent against a repo for one task."""
        ...


class FakeLLMClient:
    """Scripted, offline LLMClient for tests. Records every call."""

    def __init__(self, completions=None, agent_results=None):
        self._completions = list(completions or [])
        self._agent_results = list(agent_results or [])
        self.calls: list[tuple] = []

    async def complete(self, system: str, prompt: str) -> str:
        self.calls.append(("complete", system, prompt))
        if self._completions:
            return self._completions.pop(0)
        return "FAKE COMPLETION"

    async def run_agent(self, agent: AgentSpec, task: str, cwd) -> AgentRunResult:
        self.calls.append(("run_agent", agent.name, task))
        if self._agent_results:
            return self._agent_results.pop(0)
        return AgentRunResult(success=True, output="FAKE AGENT OUTPUT")


def resolve_model(explicit: str | None) -> str | None:
    """Model to use: explicit arg, else MANIFESTATION_MODEL env, else inherit (None)."""
    return explicit or os.environ.get("MANIFESTATION_MODEL") or None


def make_allowlist_guard(allowed):
    """A ``can_use_tool`` callback that DENIES every tool not in ``allowed``.

    This is the airtight complement to ``disallowed_tools``: it covers tools we
    never enumerated (WebFetch, Task, MCP tools, ...), so a read-only agent in an
    untrusted repo genuinely cannot reach anything outside its allowlist."""
    allowed_set = set(allowed)

    async def guard(tool_name, tool_input, context):
        from claude_agent_sdk import PermissionResultAllow, PermissionResultDeny

        if tool_name in allowed_set:
            return PermissionResultAllow()
        return PermissionResultDeny(
            message=f"tool {tool_name!r} is not permitted for this read-only agent"
        )

    return guard


def spec_to_options_kwargs(agent: AgentSpec, cwd: str, model: str | None = None) -> dict:
    """Translate an AgentSpec into ClaudeAgentOptions kwargs (pure; no SDK call)."""
    kwargs = {
        "system_prompt": agent.system_prompt,
        "allowed_tools": agent.tools,
        "permission_mode": agent.permission_mode,
        "cwd": cwd,
        "max_turns": agent.max_turns,
    }
    if agent.disallowed_tools:
        # Actually remove these from the agent's toolset (not just auto-approval).
        kwargs["disallowed_tools"] = agent.disallowed_tools
    chosen = agent.model or model
    if chosen:
        kwargs["model"] = chosen
    return kwargs


class AgentSDKClient:
    """Real LLMClient backed by claude-agent-sdk. Only used in live smoke."""

    def __init__(self, model: str | None = None):
        self.model = resolve_model(model)

    async def complete(self, system: str, prompt: str) -> str:
        from claude_agent_sdk import (
            AssistantMessage,
            ClaudeAgentOptions,
            TextBlock,
            query,
        )

        kwargs = {"system_prompt": system}
        if self.model:
            kwargs["model"] = self.model
        options = ClaudeAgentOptions(**kwargs)
        chunks: list[str] = []
        async for message in query(prompt=prompt, options=options):
            if isinstance(message, AssistantMessage):
                for block in message.content:
                    if isinstance(block, TextBlock):
                        chunks.append(block.text)
        return "".join(chunks)

    async def run_agent(self, agent: AgentSpec, task: str, cwd) -> AgentRunResult:
        from claude_agent_sdk import (
            AssistantMessage,
            ClaudeAgentOptions,
            ResultMessage,
            TextBlock,
            query,
        )

        kwargs = spec_to_options_kwargs(agent, cwd=str(cwd), model=self.model)
        if agent.strict_allowlist:
            kwargs["can_use_tool"] = make_allowlist_guard(agent.tools)
        options = ClaudeAgentOptions(**kwargs)

        chunks: list[str] = []
        success = True
        cost: float | None = None
        async for message in query(prompt=task, options=options):
            if isinstance(message, AssistantMessage):
                for block in message.content:
                    if isinstance(block, TextBlock):
                        chunks.append(block.text)
            elif isinstance(message, ResultMessage):
                if getattr(message, "is_error", False):
                    success = False
                cost = getattr(message, "total_cost_usd", None)
        return AgentRunResult(success=success, output="".join(chunks), cost_usd=cost)
