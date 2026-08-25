"""EXECUTE phase: subagent-driven development with review gates.

For each pending task, in order:
  1. an *implementer* subagent works the task test-first and reports RED/GREEN
     evidence,
  2. a read-only *reviewer* subagent verifies the work and emits a strict verdict,
  3. gate: the task passes only if the implementer ran cleanly, the reviewer ran
     cleanly, the verdict is exactly PASS, AND the implementer produced RED-then-
     GREEN evidence. Otherwise the implementer retries with the findings, up to
     ``max_attempts``; then the task is marked BLOCKED and the run pauses.

State is checkpointed after every transition so a crash/cancel is recoverable
(finding #4). Every attempt is recorded as an ``AttemptLog`` for audit (#7, #16).
An optional ``max_agent_calls`` budget bounds spend (#17). Already-BLOCKED tasks
are not silently re-blocked — they require an explicit reset (#11).
"""

from __future__ import annotations

import inspect
import re
from dataclasses import dataclass, field

from ..agents import implementer_agent, reviewer_agent
from ..llm import LLMClient
from ..state import AttemptLog, Phase, Project, Task, TaskStatus


_BULLET = re.compile(r"^\s*(?:\d+[.)]|[-*])\s*")
# The verdict token must be the WHOLE line — "VERDICT: PASS, but tests failed"
# must NOT pass (findings #3, #9).
_VERDICT = re.compile(r"^VERDICT:\s*(PASS|FAIL)\s*$", re.IGNORECASE | re.MULTILINE)
# Evidence headers must each be alone on their line (so "No RED: evidence" in a
# sentence does not count).
_RED_HDR = re.compile(r"^\s*RED:\s*$", re.IGNORECASE | re.MULTILINE)
_GREEN_HDR = re.compile(r"^\s*GREEN:\s*$", re.IGNORECASE | re.MULTILINE)
_FAIL_SIGNAL = re.compile(
    r"fail|error|assert|traceback|not ok|exit(?:ed|\s*code)?\s*[1-9]", re.IGNORECASE
)
_PASS_SIGNAL = re.compile(r"pass|(?<!\w)ok\b|0 failed|no failures|exit(?:ed)?\s*0", re.IGNORECASE)


def _parse_verdict(output: str) -> tuple[bool, list[str]]:
    """Read a whole-line `VERDICT: PASS|FAIL` plus bulleted findings.

    Substrings like BYPASS / PASSIVE / "PASS, but failed" must NOT pass."""
    match = _VERDICT.search(output)
    if not match:
        return False, ["reviewer produced no valid `VERDICT: PASS|FAIL` line"]
    passed = match.group(1).upper() == "PASS"
    findings: list[str] = []
    for line in output[match.end():].splitlines():
        cleaned = _BULLET.sub("", line).strip()
        if cleaned:
            findings.append(cleaned)
    return passed, findings


def _has_red_green_evidence(implementer_output: str) -> bool:
    """True only for a real RED-then-GREEN block (finding #2).

    Requires: a RED: header before a GREEN: header (each alone on its line),
    non-empty content under each, the RED section showing a failure signal, and
    the GREEN section showing a pass signal — so a green-only or reordered or
    empty block is rejected.
    """
    red = _RED_HDR.search(implementer_output)
    green = _GREEN_HDR.search(implementer_output)
    if not red or not green or red.start() >= green.start():
        return False
    red_body = implementer_output[red.end():green.start()].strip()
    green_body = implementer_output[green.end():].strip()
    if not red_body or not green_body:
        return False
    return bool(_FAIL_SIGNAL.search(red_body)) and bool(_PASS_SIGNAL.search(green_body))


# A run is never unbounded by default; this caps agent calls when the caller
# passes no explicit budget (finding #10).
DEFAULT_MAX_AGENT_CALLS = 40


@dataclass
class RunReport:
    completed: list[str] = field(default_factory=list)
    blocked: str | None = None
    done: bool = False
    paused: bool = False
    agent_calls: int = 0
    cost_usd: float = 0.0
    log: list[str] = field(default_factory=list)


async def _emit(callback, *args) -> None:
    if callback is None:
        return
    result = callback(*args)
    if inspect.isawaitable(result):
        await result


async def _pause(report: "RunReport", reason: str, on_progress, checkpoint) -> "RunReport":
    report.paused = True
    report.log.append(reason)
    await _emit(on_progress, f"Paused: {reason}")
    await _emit(checkpoint)
    return report


def reset_task(project: Project, task_id: str) -> Task:
    """Unblock a BLOCKED task so a later run can retry it (findings #11, #7).

    Only valid in EXECUTE and only on a BLOCKED task — resetting a completed task
    would strand a DONE project (phase=done, task=pending) that ``run`` refuses
    to touch.
    """
    if project.phase is not Phase.EXECUTE:
        raise ValueError(f"reset_task only valid in EXECUTE, not {project.phase.value}")
    for task in project.tasks:
        if task.id == task_id:
            if task.status is not TaskStatus.BLOCKED:
                raise ValueError(f"task {task_id!r} is {task.status.value}, not blocked")
            task.status = TaskStatus.PENDING
            task.attempts = 0
            task.review_findings = []
            return task
    raise ValueError(f"unknown task {task_id!r}")


def _implementer_prompt(task: Task, project: Project, findings: list[str]) -> str:
    parts = [f"Task: {task.title}", "", task.description]
    if project.spec_markdown:
        parts += ["", "Spec (for context):", project.spec_markdown]
    if findings:
        parts += ["", "A previous attempt was rejected. Address these findings:"]
        parts += [f"- {f}" for f in findings]
    return "\n".join(parts)


def _reviewer_prompt(task: Task, implementer_output: str) -> str:
    return (
        f"Task: {task.title}\n\n{task.description}\n\n"
        f"Implementer report:\n{implementer_output}\n\n"
        "Review it and emit your VERDICT."
    )


def _default_verifier():
    from ..runner import SubprocessRunner
    from .verify import verify_tdd

    runner = SubprocessRunner()

    async def verifier(test_command, cwd):
        return await verify_tdd(runner, test_command, cwd)

    return verifier


async def run(
    project: Project,
    llm: LLMClient,
    skills_text: str,
    *,
    until: int | None = None,
    max_attempts: int = 3,
    max_agent_calls: int | None = None,
    max_budget_usd: float | None = None,
    verifier=None,
    on_progress=None,
    checkpoint=None,
) -> RunReport:
    if project.phase is not Phase.EXECUTE:
        raise ValueError(f"execute not valid in phase {project.phase.value}")

    # A run is never unbounded by default (finding #10): fall back to a sane cap.
    if max_agent_calls is None:
        max_agent_calls = DEFAULT_MAX_AGENT_CALLS
    if verifier is None:
        verifier = _default_verifier()

    report = RunReport()
    implementer = implementer_agent(skills_text)
    reviewer = reviewer_agent(skills_text)
    cwd = project.repo_path
    completed_this_run = 0

    async def _gate(task: Task, log: AttemptLog, impl_success: bool) -> tuple[bool, list[str]]:
        """Verify TDD server-side, run the reviewer, and gate. Updates ``log``."""
        tdd = await verifier(task.test_command, cwd)
        review = await llm.run_agent(reviewer, _reviewer_prompt(task, log.implementer_output), cwd)
        report.agent_calls += 1
        report.cost_usd += review.cost_usd or 0.0

        verdict_pass, verdict_findings = _parse_verdict(review.output)
        # A PASS with any trailing findings is a self-contradiction -> fail (finding #4).
        contradiction = verdict_pass and bool(verdict_findings)
        ok = impl_success and review.success and verdict_pass and not contradiction and tdd.verified

        notes = list(verdict_findings)
        if contradiction:
            notes.append("PASS verdict contradicted by trailing findings")
        if not tdd.verified:
            notes.append(f"TDD not verified server-side: {tdd.detail}")
        if not impl_success:
            notes.append("implementer run failed")
        if not review.success:
            notes.append("reviewer run failed")

        log.passed = ok
        log.reviewer_output = review.output
        log.findings = notes
        log.cost_usd = (log.cost_usd or 0.0) + (review.cost_usd or 0.0)
        task.review_findings = notes
        await _emit(checkpoint)
        return ok, notes

    for task in project.tasks:
        if task.status is TaskStatus.DONE:
            continue
        if task.status is TaskStatus.BLOCKED:
            # Do not silently re-block; require an explicit reset (finding #11).
            report.blocked = task.id
            report.paused = True
            report.log.append(f"{task.title} is BLOCKED — reset it to retry")
            await _emit(on_progress, f"Blocked (needs reset): {task.title}")
            return report
        if until is not None and completed_this_run >= until:
            break
        # Don't even start a task we can't afford one attempt of (leaves it PENDING).
        if report.agent_calls + 2 > max_agent_calls:
            return await _pause(report, "agent-call budget reached", on_progress, checkpoint)
        if max_budget_usd is not None and report.cost_usd >= max_budget_usd:
            return await _pause(report, "cost budget reached", on_progress, checkpoint)

        await _emit(on_progress, f"Starting {task.title}")
        task.status = TaskStatus.IN_PROGRESS
        await _emit(checkpoint)
        findings: list[str] = []
        passed = False

        # RESUME: a crash after the implementer ran but before its review finished
        # left a pending log. Re-review the existing implementation instead of
        # re-running the implementer, so we don't duplicate its edits (finding #3).
        last = task.attempt_logs[-1] if task.attempt_logs else None
        if last is not None and not last.passed and last.reviewer_output == "":
            await _emit(on_progress, f"Resuming review of {task.title} (implementer already ran)")
            passed, findings = await _gate(task, last, impl_success=True)

        while not passed and task.attempts < max_attempts:
            if report.agent_calls + 2 > max_agent_calls:
                return await _pause(report, "agent-call budget reached", on_progress, checkpoint)
            if max_budget_usd is not None and report.cost_usd >= max_budget_usd:
                return await _pause(report, "cost budget reached", on_progress, checkpoint)

            # Run the implementer and DURABLY record its output before the reviewer
            # or verifier touch anything (finding #3).
            task.attempts += 1
            impl = await llm.run_agent(implementer, _implementer_prompt(task, project, findings), cwd)
            report.agent_calls += 1
            report.cost_usd += impl.cost_usd or 0.0
            log = AttemptLog(
                attempt=task.attempts,
                passed=False,
                implementer_output=impl.output,
                reviewer_output="",
                findings=["review pending"],
                red_green_evidence=_has_red_green_evidence(impl.output),
                cost_usd=impl.cost_usd or 0.0,
            )
            task.attempt_logs.append(log)
            await _emit(checkpoint)

            passed, findings = await _gate(task, log, impl.success)
            if passed:
                break
            await _emit(on_progress, f"{task.title}: attempt {task.attempts} rejected")

        if passed:
            task.status = TaskStatus.DONE
            report.completed.append(task.id)
            completed_this_run += 1
            await _emit(on_progress, f"Completed {task.title}")
        else:
            task.status = TaskStatus.BLOCKED
            report.blocked = task.id
            report.paused = True
            report.log.append(f"{task.title} blocked after {task.attempts} attempts")
            await _emit(on_progress, f"Blocked {task.title}")
        await _emit(checkpoint)
        if not passed:
            return report

    if all(t.status is TaskStatus.DONE for t in project.tasks):
        project.advance()  # EXECUTE -> DONE
        report.done = True
        await _emit(checkpoint)
    return report
