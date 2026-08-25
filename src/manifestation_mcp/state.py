"""Project state: the data model, phase state machine, and file persistence.

Design notes
------------
* ``Project`` is a pure pydantic model with no I/O — trivially testable.
* ``Store`` owns all persistence. Each project's authoritative state lives in the
  *target repo* at ``<repo>/.manifestation/<id>/state.json`` (human-inspectable,
  restart-safe). A tiny global registry (``<registry_root>/registry.json``) maps
  ``project_id -> repo_path`` so a project can be located by id alone.
* All writes are atomic (temp file + ``os.replace``) so a crash mid-write can
  never leave truncated/invalid JSON. Registry read-modify-write is guarded by a
  cross-process file lock so concurrent ``create`` calls can't lose entries.
"""

from __future__ import annotations

import contextlib
import json
import os
import uuid
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path

from pydantic import BaseModel, Field

try:  # POSIX advisory locking; degrade to a no-op elsewhere.
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX
    fcntl = None  # type: ignore[assignment]


class ManifestationError(Exception):
    """Base class for state errors."""


class ProjectNotFound(ManifestationError):
    pass


class IllegalTransition(ManifestationError):
    pass


class Phase(str, Enum):
    DISCOVERY = "discovery"
    SPEC = "spec"
    PLAN = "plan"
    EXECUTE = "execute"
    DONE = "done"


# The workflow is linear; each phase has exactly one successor.
_NEXT: dict[Phase, Phase] = {
    Phase.DISCOVERY: Phase.SPEC,
    Phase.SPEC: Phase.PLAN,
    Phase.PLAN: Phase.EXECUTE,
    Phase.EXECUTE: Phase.DONE,
}


class TaskStatus(str, Enum):
    PENDING = "pending"
    IN_PROGRESS = "in_progress"
    DONE = "done"
    BLOCKED = "blocked"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class AttemptLog(BaseModel):
    """Audit record for one implementer+reviewer attempt on a task."""

    attempt: int
    passed: bool
    implementer_output: str = ""
    reviewer_output: str = ""
    findings: list[str] = Field(default_factory=list)
    red_green_evidence: bool = False
    cost_usd: float | None = None
    at: str = Field(default_factory=_now)


class Task(BaseModel):
    id: str
    title: str
    description: str
    test_command: str | None = None
    status: TaskStatus = TaskStatus.PENDING
    attempts: int = 0
    review_findings: list[str] = Field(default_factory=list)
    # Audit trail: full evidence for every attempt (findings 7 & 16).
    attempt_logs: list[AttemptLog] = Field(default_factory=list)


class SpecChunk(BaseModel):
    id: str
    heading: str
    body: str
    approved: bool = False
    feedback: list[str] = Field(default_factory=list)


class DiscoveryRound(BaseModel):
    questions: list[str]
    answers: list[str] | None = None


class Project(BaseModel):
    id: str
    brief: str
    repo_path: Path
    phase: Phase = Phase.DISCOVERY
    created_at: str = Field(default_factory=_now)
    updated_at: str = Field(default_factory=_now)

    discovery_rounds: list[DiscoveryRound] = Field(default_factory=list)
    spec_chunks: list[SpecChunk] = Field(default_factory=list)
    spec_markdown: str | None = None
    plan_markdown: str | None = None
    plan_approved: bool = False
    tasks: list[Task] = Field(default_factory=list)

    def advance(self) -> Phase:
        """Move to the next phase in the linear workflow.

        Raises ``IllegalTransition`` if already DONE.
        """
        if self.phase not in _NEXT:
            raise IllegalTransition(f"cannot advance from terminal phase {self.phase.value}")
        self.phase = _NEXT[self.phase]
        self.updated_at = _now()
        return self.phase


class ProjectSummary(BaseModel):
    id: str
    brief: str
    phase: Phase
    repo_path: Path


def _atomic_write(path: Path, text: str) -> None:
    """Write ``text`` to ``path`` atomically (temp file + os.replace)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f".{path.name}.tmp-{uuid.uuid4().hex}"
    tmp.write_text(text)
    os.replace(tmp, path)


def acquire_file_lock(lock_path: Path):
    """Take a cross-process advisory lock; returns a handle for release_file_lock."""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fh = open(lock_path, "w")
    if fcntl is not None:
        fcntl.flock(fh, fcntl.LOCK_EX)
    return fh


def release_file_lock(fh) -> None:
    if fcntl is not None:
        fcntl.flock(fh, fcntl.LOCK_UN)
    fh.close()


@contextlib.contextmanager
def _file_lock(lock_path: Path):
    """Cross-process advisory lock (no-op on platforms without fcntl)."""
    fh = acquire_file_lock(lock_path)
    try:
        yield
    finally:
        release_file_lock(fh)


class Store:
    """Filesystem-backed project store with a global id -> repo registry."""

    def __init__(self, registry_root: Path):
        self.registry_root = Path(registry_root)
        self.registry_root.mkdir(parents=True, exist_ok=True)

    # -- paths -----------------------------------------------------------------
    @property
    def _registry_file(self) -> Path:
        return self.registry_root / "registry.json"

    @property
    def _registry_lock(self) -> Path:
        return self.registry_root / "registry.lock"

    def project_lock_path(self, project_id: str) -> Path:
        return self.registry_root / f"{project_id}.lock"

    def _state_file(self, repo_path: Path, project_id: str) -> Path:
        return Path(repo_path) / ".manifestation" / project_id / "state.json"

    def write_artifact(self, project: Project, filename: str, content: str) -> Path:
        """Write a human-readable artifact (spec.md, plan.md) beside the state."""
        path = Path(project.repo_path) / ".manifestation" / project.id / filename
        _atomic_write(path, content)
        return path

    # -- registry --------------------------------------------------------------
    def _read_registry(self) -> dict[str, str]:
        if not self._registry_file.exists():
            return {}
        try:
            return json.loads(self._registry_file.read_text())
        except json.JSONDecodeError:
            return {}

    def _write_registry(self, reg: dict[str, str]) -> None:
        _atomic_write(self._registry_file, json.dumps(reg, indent=2))

    # -- public API ------------------------------------------------------------
    def create(self, brief: str, repo_path: Path) -> Project:
        project_id = f"proj-{uuid.uuid4().hex[:8]}"
        project = Project(id=project_id, brief=brief, repo_path=Path(repo_path))
        with _file_lock(self._registry_lock):
            reg = self._read_registry()
            reg[project_id] = str(Path(repo_path))
            self._write_registry(reg)
        self.save(project)
        return project

    def save(self, project: Project) -> None:
        project.updated_at = _now()
        path = self._state_file(project.repo_path, project.id)
        _atomic_write(path, project.model_dump_json(indent=2))

    def load(self, project_id: str) -> Project:
        reg = self._read_registry()
        repo_path = reg.get(project_id)
        if repo_path is None:
            raise ProjectNotFound(project_id)
        path = self._state_file(Path(repo_path), project_id)
        if not path.exists():
            raise ProjectNotFound(project_id)
        return Project.model_validate_json(path.read_text())

    def list(self) -> list[ProjectSummary]:
        summaries: list[ProjectSummary] = []
        for project_id in self._read_registry():
            try:
                p = self.load(project_id)
            except ProjectNotFound:
                continue
            summaries.append(
                ProjectSummary(id=p.id, brief=p.brief, phase=p.phase, repo_path=p.repo_path)
            )
        return summaries
