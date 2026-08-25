"""Subagent presets used by the PLAN and EXECUTE phases.

An ``AgentSpec`` is a small, SDK-agnostic description of a subagent. The real
LLM client (``llm.AgentSDKClient``) translates it into Claude Agent SDK options;
tests can construct and inspect specs without importing the SDK at all.

Security note: only the implementer is granted write/execute tools. The reviewer
and planner are read-only (no ``Bash``, no ``Write``/``Edit``) — there is no
sandbox here, so ``Bash`` in a repo means arbitrary code execution, and read-only
agents must not have it. See finding #2.
"""

from __future__ import annotations

from dataclasses import dataclass, field

READ_ONLY_TOOLS = ["Read", "Grep", "Glob"]
# Tools that can modify the repo or execute code. Read-only agents must have these
# in `disallowed_tools` — being merely absent from `allowed_tools` only removes
# auto-approval, it does NOT remove them from the model's toolset (finding #1).
MUTATING_TOOLS = ["Bash", "Write", "Edit", "MultiEdit", "NotebookEdit"]


@dataclass
class AgentSpec:
    name: str
    description: str
    system_prompt: str
    tools: list[str] = field(default_factory=list)
    disallowed_tools: list[str] = field(default_factory=list)
    # When True, a permission callback denies EVERY tool not in ``tools`` — an
    # airtight allowlist that also covers tools we didn't enumerate (WebFetch,
    # Task, MCP tools, ...), not just the disallowed_tools list (finding: isolation).
    strict_allowlist: bool = False
    permission_mode: str = "acceptEdits"
    model: str | None = None
    max_turns: int = 30


_IMPLEMENTER_PROMPT = """\
You are an implementer working ONE task from an approved plan. Work strictly
test-first (true red/green TDD). The server VERIFIES your work by running the
test command itself and by re-running it against your test-only commit — so the
git history below is mandatory, not decorative. Fabricated output will be caught.

1. Write the smallest failing test that expresses the task. RUN it, confirm it
   fails for the right reason (RED), then **commit ONLY the test** (this is the
   red commit). Do not write production code yet.
2. Write the minimum production code to make that test pass. RUN the whole suite,
   confirm GREEN, then **commit the implementation** (this is the green commit).
3. Refactor only what this task touches, keeping the suite green; amend/extend the
   green commit if needed. The test-only commit must remain in history.

Honor YAGNI and DRY. Do not exceed the task's scope. End your report with:

  TEST COMMAND: <the exact command that runs this task's test>
  RED:
  <the failing run output>
  GREEN:
  <the passing run output>

Relevant skills:
{skills}
"""

_REVIEWER_PROMPT = """\
You are a strict reviewer. You are READ-ONLY: you have no shell and cannot modify
files. Verify the implementer's work on this task by reading the code and tests
and by inspecting the RED/GREEN evidence block in the implementer's report.

Check:
- Is there a genuine RED (a failing test) BEFORE the GREEN (passing suite)? If the
  evidence block is missing, fabricated-looking, or shows green-only, FAIL.
- Does the change match the task, and ONLY the task (no scope creep)?
- Correctness: edge cases, error paths, untested behavior.
- YAGNI / DRY violations.

Respond with a verdict line that is EXACTLY `VERDICT: PASS` or `VERDICT: FAIL`.
On PASS, output ONLY that line and nothing after it — any text after a PASS is
treated as a contradiction and fails the task. On FAIL, follow the verdict line
with a short bulleted list of findings.

Relevant skills:
{skills}
"""

_PLANNER_PROMPT = """\
You are a planner. You are READ-ONLY: inspect the target repository (existing
files, architecture, test framework, conventions, dependencies) so the plan names
REAL files, real test commands, and reuses existing code.

Produce an implementation plan as Markdown. Break the work into the SMALLEST
sensible tasks. Each task is a `## ` section whose heading is a short title. Each
task body MUST contain:
- the failing test to write first (true red/green TDD);
- a line exactly of the form `Test command: <cmd>` giving the shell command that
  runs THIS task's test (e.g. `Test command: pytest tests/test_x.py`) — the server
  runs it to verify red/green, so it must be real and runnable;
- the minimum production code to make it pass;
- the specific file(s) to touch.

Apply YAGNI and DRY. Order tasks so each builds on the last. No task larger than
~30 minutes. Do not write any code or modify any file — only produce the plan.

Relevant skills:
{skills}
"""


def implementer_agent(skills_text: str) -> AgentSpec:
    return AgentSpec(
        name="implementer",
        description="Implements one plan task test-first (red/green TDD).",
        system_prompt=_IMPLEMENTER_PROMPT.format(skills=skills_text or "(none)"),
        tools=["Read", "Write", "Edit", "Bash", "Grep", "Glob"],
        permission_mode="acceptEdits",
    )


def reviewer_agent(skills_text: str) -> AgentSpec:
    return AgentSpec(
        name="reviewer",
        description="Reviews one task's implementation; strictly read-only.",
        system_prompt=_REVIEWER_PROMPT.format(skills=skills_text or "(none)"),
        tools=list(READ_ONLY_TOOLS),
        disallowed_tools=list(MUTATING_TOOLS),
        strict_allowlist=True,
        permission_mode="default",
    )


def planner_agent(skills_text: str) -> AgentSpec:
    return AgentSpec(
        name="planner",
        description="Inspects the repo and writes a bite-sized TDD plan; read-only.",
        system_prompt=_PLANNER_PROMPT.format(skills=skills_text or "(none)"),
        tools=list(READ_ONLY_TOOLS),
        disallowed_tools=list(MUTATING_TOOLS),
        strict_allowlist=True,
        permission_mode="default",
    )
