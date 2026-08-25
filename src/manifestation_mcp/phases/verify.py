"""Server-side TDD verification — proof, not prose.

The implementer's RED/GREEN text can be fabricated, so the server verifies it by
running the test command itself:

* GREEN: run the task's test command at HEAD; it must pass (exit 0).
* RED: the implementer commits the failing test first, then the implementation.
  We check out ``HEAD~1`` (the test-only commit) in a throwaway git worktree and
  run the same test command there; it must FAIL (non-zero). That proves a real
  failing test preceded the implementation.

Everything is fail-closed: a missing test command, a non-git repo, or any git
error yields an unverified result, which the gate treats as a failure.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from ..runner import CommandRunner


@dataclass
class TddResult:
    green: bool
    red: bool
    detail: str = ""

    @property
    def verified(self) -> bool:
        return self.green and self.red


async def verify_tdd(runner: CommandRunner, test_command: str | None, cwd) -> TddResult:
    if not test_command:
        return TddResult(False, False, "no test command declared for this task")

    # GREEN: the suite must pass at HEAD.
    green_run = await runner.run(test_command, cwd)
    green = green_run.ok
    if not green:
        return TddResult(False, False, "test command did not pass at HEAD (no verified GREEN)")

    # RED: run the test at HEAD~1 (the test-only commit) in a throwaway worktree.
    wt = f"{cwd}/.manifestation/verify-{uuid.uuid4().hex[:8]}"
    added = await runner.run(f'git -C "{cwd}" worktree add --detach "{wt}" HEAD~1', cwd)
    if not added.ok:
        return TddResult(green, False, "could not check out HEAD~1 to verify RED (fail-closed)")
    try:
        red_run = await runner.run(test_command, wt)
        red = not red_run.ok  # the test must FAIL without the implementation
        detail = "verified" if red else "test passed at HEAD~1 — no real failing test preceded code"
    finally:
        await runner.run(f'git -C "{cwd}" worktree remove --force "{wt}"', cwd)
    return TddResult(green, red, detail)
