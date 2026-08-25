"""SPEC phase: draft a spec from discovery, then get chunk-by-chunk sign-off.

The spec is drafted once (on the first ``next_spec_chunk`` call), split into
``## ``-delimited chunks short enough to read, and walked one at a time. Each
chunk is either approved or revised (re-drafted with feedback). When every chunk
is approved the assembled spec is stored on the project and the phase advances
to PLAN.
"""

from __future__ import annotations

from dataclasses import dataclass

from ..llm import LLMClient
from ..state import Phase, Project, SpecChunk


class SpecError(Exception):
    pass


# A chunk must be short enough to actually read in one sitting. Oversized
# sections are split further by paragraph so "digestible chunks" stays true.
MAX_CHUNK_CHARS = 1500


def _hard_split(text: str) -> list[str]:
    """Break a single oversized run of text into <=MAX_CHUNK_CHARS pieces.

    Prefers to cut on a whitespace boundary so a giant paragraph with no blank
    lines is still bounded (finding #6)."""
    pieces: list[str] = []
    while len(text) > MAX_CHUNK_CHARS:
        cut = text.rfind(" ", 0, MAX_CHUNK_CHARS)
        if cut <= 0:
            cut = MAX_CHUNK_CHARS
        pieces.append(text[:cut].strip())
        text = text[cut:].strip()
    if text:
        pieces.append(text)
    return pieces


def _split_body(heading: str, body: str) -> list[SpecChunk]:
    """Split one section's body into <=MAX_CHUNK_CHARS chunks."""
    body = body.strip()
    if len(body) <= MAX_CHUNK_CHARS:
        return [SpecChunk(id="", heading=heading, body=body)]
    grouped: list[str] = []
    current = ""
    for para in body.split("\n\n"):
        candidate = f"{current}\n\n{para}".strip() if current else para
        if len(candidate) > MAX_CHUNK_CHARS and current:
            grouped.append(current)
            current = para
        else:
            current = candidate
    if current:
        grouped.append(current)
    # A single paragraph can still exceed the limit — hard-split those.
    parts: list[str] = []
    for group in grouped:
        parts.extend(_hard_split(group) if len(group) > MAX_CHUNK_CHARS else [group])
    return [
        SpecChunk(id="", heading=heading if i == 0 else f"{heading} (cont. {i})", body=p)
        for i, p in enumerate(parts)
    ]


def _split_into_chunks(markdown: str) -> list[SpecChunk]:
    sections: list[tuple[str, str]] = []
    heading: str | None = None
    body: list[str] = []
    preamble: list[str] = []

    def flush() -> None:
        nonlocal heading, body
        if heading is not None:
            sections.append((heading, "\n".join(body).strip()))
        heading, body = None, []

    for line in markdown.splitlines():
        if line.startswith("## "):
            flush()
            heading = line[3:].strip()
        elif heading is None:
            preamble.append(line)
        else:
            body.append(line)
    flush()

    pre = "\n".join(l for l in preamble if not l.startswith("# ")).strip()
    if pre:
        sections.insert(0, ("Overview", pre))

    chunks: list[SpecChunk] = []
    for h, b in sections:
        chunks.extend(_split_body(h, b))
    for i, chunk in enumerate(chunks, 1):
        chunk.id = f"c{i}"
    return chunks


def _assemble(chunks: list[SpecChunk]) -> str:
    return "\n\n".join(f"## {c.heading}\n\n{c.body}" for c in chunks)


@dataclass
class SpecView:
    chunk: SpecChunk | None
    index: int
    total: int
    complete: bool


@dataclass
class ReviewResult:
    finalized: bool
    view: SpecView


_DRAFT_SYSTEM = """\
Write a concise implementation spec as Markdown from the discovery transcript.
Use short `## ` sections (Overview, then the key areas). Each section should be
readable in under a minute. No code, no fluff — just what to build and why.
"""

_REVISE_SYSTEM = """\
Rewrite a single spec section given reviewer feedback. Return ONLY the new body
text for that section (no `##` heading line). Keep it tight.
"""


def _transcript(project: Project) -> str:
    parts = [f"Brief: {project.brief}"]
    for rnd in project.discovery_rounds:
        for q, a in zip(rnd.questions, rnd.answers or []):
            parts.append(f"Q: {q}\nA: {a}")
    return "\n".join(parts)


def _current_view(project: Project, finalized: bool = False) -> SpecView:
    total = len(project.spec_chunks)
    for i, chunk in enumerate(project.spec_chunks, 1):
        if not chunk.approved:
            return SpecView(chunk=chunk, index=i, total=total, complete=False)
    return SpecView(chunk=None, index=total, total=total, complete=True)


async def next_spec_chunk(project: Project, llm: LLMClient) -> SpecView:
    if project.phase is not Phase.SPEC:
        raise SpecError(f"spec not valid in phase {project.phase.value}")
    if not project.spec_chunks:
        markdown = await llm.complete(system=_DRAFT_SYSTEM, prompt=_transcript(project))
        chunks = _split_into_chunks(markdown)
        if not chunks:
            raise SpecError("model returned an empty spec draft")
        project.spec_chunks = chunks
    return _current_view(project)


async def review_spec_chunk(
    project: Project, decision: str, feedback: str | None, llm: LLMClient
) -> ReviewResult:
    if project.phase is not Phase.SPEC:
        raise SpecError(f"spec not valid in phase {project.phase.value}")
    view = _current_view(project)
    if view.chunk is None:
        raise SpecError("no pending spec chunk to review")
    chunk = view.chunk

    if decision == "approve":
        chunk.approved = True
    elif decision == "revise":
        if feedback:
            chunk.feedback.append(feedback)
        prompt = (
            f"Section: {chunk.heading}\n\nCurrent body:\n{chunk.body}\n\n"
            f"Feedback:\n{feedback or '(none)'}"
        )
        new_body = (await llm.complete(system=_REVISE_SYSTEM, prompt=prompt)).strip()
        if not new_body:
            raise SpecError("revision produced an empty body")
        # The revision may itself be oversized: re-split so bounds still hold (#6).
        replacement = _split_body(chunk.heading, new_body)
        for c in replacement:
            c.feedback = list(chunk.feedback)
        idx = project.spec_chunks.index(chunk)
        project.spec_chunks[idx : idx + 1] = replacement
        for i, c in enumerate(project.spec_chunks, 1):
            c.id = f"c{i}"
    else:
        raise SpecError(f"unknown decision {decision!r}")

    if all(c.approved for c in project.spec_chunks):
        project.spec_markdown = _assemble(project.spec_chunks)
        project.advance()  # SPEC -> PLAN
        return ReviewResult(finalized=True, view=_current_view(project, finalized=True))

    return ReviewResult(finalized=False, view=_current_view(project))
