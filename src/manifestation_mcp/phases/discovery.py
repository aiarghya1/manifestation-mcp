"""DISCOVERY phase: interview the user before any code is written.

The server generates Socratic questions from the brief, captures the answers,
and asks the model whether requirements are clear enough to advance to SPEC or
whether another round of questions is warranted.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from ..llm import LLMClient
from ..state import DiscoveryRound, Phase, Project


class DiscoveryError(Exception):
    pass


_BULLET = re.compile(r"^\s*(?:\d+[.)]|[-*])\s*")


def _parse_questions(text: str) -> list[str]:
    """Turn a bulleted/numbered model reply into a clean list of questions."""
    questions: list[str] = []
    for line in text.splitlines():
        stripped = _BULLET.sub("", line).strip()
        if stripped:
            questions.append(stripped)
    return questions


_DECISION = re.compile(r"DECISION:\s*(\S+)", re.IGNORECASE)


def _parse_decision(text: str) -> tuple[str, list[str]]:
    """Parse a decision reply strictly.

    Only advances when the token immediately after ``DECISION:`` is exactly
    ``ADVANCE`` — so "DO NOT ADVANCE" or "MORE, do not advance" correctly do NOT
    advance (finding #10). The remaining lines are follow-up questions.
    """
    lines = text.splitlines()
    first = lines[0] if lines else ""
    match = _DECISION.search(first)
    token = match.group(1).upper().strip(",.;:!") if match else ""
    if token == "ADVANCE":
        return "advance", []
    followups = _parse_questions("\n".join(lines[1:]))
    return "more", followups


def _transcript(project: Project) -> str:
    parts: list[str] = [f"Brief: {project.brief}"]
    for i, rnd in enumerate(project.discovery_rounds, 1):
        parts.append(f"\nRound {i} questions:")
        parts.extend(f"  - {q}" for q in rnd.questions)
        if rnd.answers is not None:
            parts.append("Round {} answers:".format(i))
            parts.extend(f"  - {a}" for a in rnd.answers)
    return "\n".join(parts)


@dataclass
class DiscoveryResult:
    advanced: bool
    questions: list[str] = field(default_factory=list)


_QUESTION_SYSTEM = """\
You are a senior engineer doing discovery. The user wants to build something but
you must NOT propose code yet. Ask 3-6 short, high-signal questions that surface
the real goal, users, scope, constraints, and success criteria. One question per
line. No preamble.
"""

_DECISION_SYSTEM = """\
Given the discovery transcript, decide if requirements are clear enough to write
a spec. Reply with `DECISION: ADVANCE` if yes. Otherwise reply `DECISION: MORE`
on the first line, then 2-4 targeted follow-up questions, one per line.
"""


async def start_discovery(project: Project, llm: LLMClient) -> list[str]:
    """Generate the first round of interview questions."""
    if project.phase is not Phase.DISCOVERY:
        raise DiscoveryError(f"discovery not valid in phase {project.phase.value}")
    text = await llm.complete(system=_QUESTION_SYSTEM, prompt=_transcript(project))
    questions = _parse_questions(text)
    if not questions:
        raise DiscoveryError("model returned no interview questions")
    project.discovery_rounds.append(DiscoveryRound(questions=questions, answers=None))
    return questions


async def record_answers_and_decide(
    project: Project, answers: list[str], llm: LLMClient
) -> DiscoveryResult:
    """Attach answers to the open round, then decide advance vs. more questions."""
    if project.phase is not Phase.DISCOVERY:
        raise DiscoveryError(f"discovery not valid in phase {project.phase.value}")
    if not project.discovery_rounds or project.discovery_rounds[-1].answers is not None:
        raise DiscoveryError("no pending discovery round to answer")

    pending = project.discovery_rounds[-1]
    # Reject empty / mismatched answers so discovery can't advance on no input (#8).
    if len(answers) != len(pending.questions):
        raise DiscoveryError(
            f"expected {len(pending.questions)} answers, got {len(answers)}"
        )
    if any(not str(a).strip() for a in answers):
        raise DiscoveryError("answers must be non-empty")

    pending.answers = answers

    decision, followups = _parse_decision(
        await llm.complete(system=_DECISION_SYSTEM, prompt=_transcript(project))
    )
    if decision == "advance":
        project.advance()  # DISCOVERY -> SPEC
        return DiscoveryResult(advanced=True)

    if not followups:
        raise DiscoveryError("model asked for more discovery but gave no questions")
    project.discovery_rounds.append(DiscoveryRound(questions=followups, answers=None))
    return DiscoveryResult(advanced=False, questions=followups)
