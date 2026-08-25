"""PLAN phase: turn the approved spec into a bite-sized red/green TDD task list.

The plan must be followable by "an enthusiastic junior engineer with poor taste,
no judgement, no project context, and an aversion to testing" — so every task is
small, self-contained, and starts with a failing test. Emphasis: true TDD,
YAGNI, DRY.

Planning runs as a read-only *planner* subagent with the target repo as its cwd
(finding #9) so the plan can name real files, real test commands, and reuse
existing code. The generated plan is validated (#8) and does NOT auto-advance —
the user must approve it via ``approve_plan`` (#6).
"""

from __future__ import annotations

import re

from ..agents import planner_agent
from ..llm import LLMClient
from ..state import Phase, Project, Task


class PlanError(Exception):
    pass


# A task must describe a test-first step, and must not tell the reader to skip
# testing (finding #5 — the bare substring "test" was too weak).
_TEST_FIRST = re.compile(
    r"failing test|write (?:a |the )?test|test that|test first|red/green|red then green|assert",
    re.IGNORECASE,
)
_ANTI_TEST = re.compile(
    r"skip(?:ping)? (?:the )?tests?|no tests?|without tests?|don'?t (?:write|bother|add).{0,20}tests?",
    re.IGNORECASE,
)
_TEST_CMD = re.compile(r"(?im)^\s*test command:\s*(.+?)\s*$")
MIN_TASK_BODY_CHARS = 20


def _extract_test_command(body: str) -> str | None:
    match = _TEST_CMD.search(body)
    if not match:
        return None
    return match.group(1).strip().strip("`").strip() or None


def _parse_tasks(markdown: str) -> list[Task]:
    tasks: list[Task] = []
    heading: str | None = None
    body: list[str] = []

    def flush() -> None:
        nonlocal heading, body
        if heading is not None:
            text = "\n".join(body).strip()
            tasks.append(
                Task(id="", title=heading, description=text, test_command=_extract_test_command(text))
            )
        heading, body = None, []

    for line in markdown.splitlines():
        if line.startswith("## "):
            flush()
            heading = line[3:].strip()
        elif heading is not None:
            body.append(line)
    flush()

    for i, task in enumerate(tasks, 1):
        task.id = f"t{i}"
    return tasks


def _validate_tasks(tasks: list[Task]) -> None:
    """Reject plans that would let malformed output unlock execution (findings #5, #8)."""
    if not tasks:
        raise PlanError("plan produced no tasks")
    for task in tasks:
        body = task.description.strip()
        label = f"task {task.id!r} ({task.title!r})"
        if len(body) < MIN_TASK_BODY_CHARS:
            raise PlanError(f"{label} body is too short to be actionable")
        if _ANTI_TEST.search(body):
            raise PlanError(f"{label} tells the reader to skip testing")
        if not _TEST_FIRST.search(body):
            raise PlanError(f"{label} does not specify a test-first step")
        if not task.test_command:
            raise PlanError(f"{label} has no `Test command:` line for the server to verify")


async def make_plan(project: Project, llm: LLMClient, skills_text: str = "") -> list[Task]:
    if project.phase is not Phase.PLAN:
        raise PlanError(f"plan not valid in phase {project.phase.value}")
    prompt = (
        f"Spec:\n{project.spec_markdown or '(missing spec)'}\n\n"
        "Inspect the repository, then write the plan."
    )
    result = await llm.run_agent(planner_agent(skills_text), prompt, project.repo_path)
    if not result.success:
        raise PlanError("planner agent failed")
    tasks = _parse_tasks(result.output)
    _validate_tasks(tasks)
    project.plan_markdown = result.output
    project.tasks = tasks
    project.plan_approved = False
    return tasks


def approve_plan(project: Project) -> None:
    """User sign-off: advance PLAN -> EXECUTE (finding #6)."""
    if project.phase is not Phase.PLAN:
        raise PlanError(f"cannot approve plan in phase {project.phase.value}")
    if not project.tasks:
        raise PlanError("no plan to approve; call make_plan first")
    project.plan_approved = True
    project.advance()  # PLAN -> EXECUTE
