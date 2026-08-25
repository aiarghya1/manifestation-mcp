"""Loader for the bundled Markdown skills library.

Skills live as ``.md`` files under ``skills/`` and are concatenated into the
implementer/reviewer subagent prompts. Kept as data files so new skills can be
added without touching code.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

_SKILLS_DIR = Path(__file__).parent / "skills"


@lru_cache(maxsize=1)
def skills_text() -> str:
    """Concatenate all bundled skills into one prompt-injectable string."""
    if not _SKILLS_DIR.is_dir():
        return ""
    parts: list[str] = []
    for path in sorted(_SKILLS_DIR.glob("*.md")):
        parts.append(f"### {path.stem}\n{path.read_text().strip()}")
    return "\n\n".join(parts)


def skill_names() -> list[str]:
    """Names (file stems) of the bundled skills."""
    if not _SKILLS_DIR.is_dir():
        return []
    return [p.stem for p in sorted(_SKILLS_DIR.glob("*.md"))]


def read_skill(name: str) -> str:
    """Return one skill's Markdown by name, or raise KeyError if unknown."""
    path = _SKILLS_DIR / f"{name}.md"
    if not path.is_file():
        raise KeyError(name)
    return path.read_text()
