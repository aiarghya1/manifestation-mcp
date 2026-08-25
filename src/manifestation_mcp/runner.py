"""An injectable shell-command boundary.

Used by the TDD verifier to run test commands and git plumbing itself, rather
than trusting the implementer's prose. Real work goes through ``SubprocessRunner``;
tests inject ``FakeCommandRunner`` and script exit codes.
"""

from __future__ import annotations

import asyncio
import inspect
from dataclasses import dataclass
from typing import Callable, Protocol, runtime_checkable


@dataclass
class CommandResult:
    exit_code: int
    stdout: str = ""
    stderr: str = ""

    @property
    def ok(self) -> bool:
        return self.exit_code == 0


@runtime_checkable
class CommandRunner(Protocol):
    async def run(self, command: str, cwd) -> CommandResult:
        ...


class SubprocessRunner:
    """Runs commands via the shell, with a per-command timeout."""

    def __init__(self, timeout: float = 600.0):
        self.timeout = timeout

    async def run(self, command: str, cwd) -> CommandResult:
        proc = await asyncio.create_subprocess_shell(
            command,
            cwd=str(cwd),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            out, err = await asyncio.wait_for(proc.communicate(), timeout=self.timeout)
        except asyncio.TimeoutError:
            proc.kill()
            return CommandResult(exit_code=124, stdout="", stderr="timed out")
        return CommandResult(
            exit_code=proc.returncode if proc.returncode is not None else 1,
            stdout=out.decode(errors="replace"),
            stderr=err.decode(errors="replace"),
        )


class FakeCommandRunner:
    """Offline runner for tests. Delegate to a handler(command, cwd) -> CommandResult."""

    def __init__(self, handler: Callable[[str, object], CommandResult] | None = None):
        self._handler = handler
        self.calls: list[tuple[str, str]] = []

    async def run(self, command: str, cwd) -> CommandResult:
        self.calls.append((command, str(cwd)))
        if self._handler is None:
            return CommandResult(exit_code=0)
        result = self._handler(command, cwd)
        if inspect.isawaitable(result):  # pragma: no cover - convenience
            result = await result
        return result
