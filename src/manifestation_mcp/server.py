"""The MCP server entrypoint.

``build_server(store, llm)`` constructs the ``MCPServer`` and registers every
tool, prompt, and resource as closures over a shared ``Store`` and ``LLMClient``.
Phase logic lives in ``manifestation_mcp.phases``; this module is just wiring —
load state, call the phase, persist, return a small JSON-able dict.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections import defaultdict
from pathlib import Path

from mcp.server.mcpserver import Context, MCPServer

from . import __version__
from .llm import LLMClient
from .phases import discovery, execute, plan, spec
from .prompts import MANIFESTATION_PROMPT
from .skills import read_skill, skills_text
from .state import Store, acquire_file_lock, release_file_lock

INSTRUCTIONS = """\
Manifestation makes you design-first. When the user wants to build something, do
NOT start writing code. Call `start_project` first and follow the phases it
drives: DISCOVERY (interview) -> SPEC (chunked sign-off) -> PLAN (TDD tasks) ->
EXECUTE (subagent-driven, reviewed) -> DONE.
"""


def _default_store() -> Store:
    return Store(registry_root=Path.home() / ".manifestation")


def _default_llm() -> LLMClient:
    from .llm import AgentSDKClient

    return AgentSDKClient()


def build_server(
    store: Store | None = None, llm: LLMClient | None = None, verifier=None
) -> MCPServer:
    """Construct the configured Manifestation MCP server.

    ``verifier`` is the server-side TDD verifier used by the execute loop; leave it
    None for the real git/subprocess verifier, or inject a fake in tests."""
    store = store or _default_store()
    llm = llm or _default_llm()

    server = MCPServer(name="manifestation", version=__version__, instructions=INSTRUCTIONS)

    # Serialize mutating tool calls per project: an in-process asyncio lock (same
    # process) plus a cross-process file lock (multiple server processes), so two
    # requests can't interleave writes or run the same task twice (findings #4, #5).
    locks: dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)

    @contextlib.asynccontextmanager
    async def _locked(project_id: str):
        async with locks[project_id]:
            lock_path = store.project_lock_path(project_id)
            fh = await asyncio.to_thread(acquire_file_lock, lock_path)
            try:
                yield
            finally:
                await asyncio.to_thread(release_file_lock, fh)

    @server.tool(description="Liveness check. Returns the server name and version.")
    def health() -> dict:
        return {"server": "manifestation", "version": __version__, "status": "ok"}

    @server.tool(
        description=(
            "Begin a design-first project. Creates state and returns the first "
            "interview questions. Ask the user these; do NOT write code yet."
        )
    )
    async def start_project(brief: str, repo_path: str) -> dict:
        resolved = Path(repo_path).expanduser()
        if not resolved.is_dir():
            raise ValueError(f"repo_path is not an existing directory: {repo_path}")
        project = store.create(brief=brief, repo_path=resolved)
        questions = await discovery.start_discovery(project, llm)
        store.save(project)
        return {
            "project_id": project.id,
            "phase": project.phase.value,
            "questions": questions,
            "instruction": "Ask the user these questions. Do not write code yet.",
        }

    @server.tool(
        description=(
            "Submit the user's answers to the current discovery questions. Returns "
            "either more questions or advances the project to the SPEC phase."
        )
    )
    async def submit_answers(project_id: str, answers: list[str]) -> dict:
        async with _locked(project_id):
            project = store.load(project_id)
            result = await discovery.record_answers_and_decide(project, answers, llm)
            store.save(project)
            return {
                "project_id": project.id,
                "phase": project.phase.value,
                "advanced": result.advanced,
                "questions": result.questions,
            }

    @server.tool(
        description="Get the next spec chunk to show the user for sign-off (drafts the spec on first call)."
    )
    async def next_spec_chunk(project_id: str) -> dict:
        async with _locked(project_id):
            project = store.load(project_id)
            view = await spec.next_spec_chunk(project, llm)
            store.save(project)
            return _spec_view_dict(view)

    @server.tool(
        description="Approve or revise the current spec chunk. 'approve' advances; 'revise' redrafts with feedback."
    )
    async def review_spec_chunk(
        project_id: str, decision: str, feedback: str | None = None
    ) -> dict:
        async with _locked(project_id):
            project = store.load(project_id)
            result = await spec.review_spec_chunk(project, decision, feedback, llm)
            if result.finalized and project.spec_markdown:
                store.write_artifact(project, "spec.md", project.spec_markdown)
            store.save(project)
            out = {"finalized": result.finalized, "phase": project.phase.value}
            out.update(_spec_view_dict(result.view))
            return out

    @server.tool(
        description=(
            "Generate the bite-sized red/green TDD plan (repo-aware). Returns the full "
            "task bodies for the user to review. Does NOT start execution — call "
            "approve_plan after the user signs off."
        )
    )
    async def make_plan(project_id: str) -> dict:
        async with _locked(project_id):
            project = store.load(project_id)
            tasks = await plan.make_plan(project, llm, skills_text=skills_text())
            if project.plan_markdown:
                store.write_artifact(project, "plan.md", project.plan_markdown)
            store.save(project)
            return {
                "phase": project.phase.value,
                "plan_approved": project.plan_approved,
                "task_count": len(tasks),
                "tasks": [{"id": t.id, "title": t.title, "description": t.description} for t in tasks],
                "instruction": "Show the user this plan and get a 'go' before calling approve_plan.",
            }

    @server.tool(
        description="Record the user's approval of the generated plan and advance to EXECUTE."
    )
    async def approve_plan(project_id: str) -> dict:
        async with _locked(project_id):
            project = store.load(project_id)
            plan.approve_plan(project)
            store.save(project)
            return {"phase": project.phase.value, "plan_approved": project.plan_approved}

    @server.tool(
        description=(
            "Run the subagent-driven execution loop: implementer -> server-verified "
            "TDD gate -> reviewer, per task. 'until' stops after N tasks; "
            "'max_agent_calls' and 'max_budget_usd' cap spend. Requires an approved "
            "plan. Long-running; streams progress; checkpoints per step."
        )
    )
    async def run(
        project_id: str,
        until: int | None = None,
        max_agent_calls: int | None = None,
        max_budget_usd: float | None = None,
        ctx: Context | None = None,
    ) -> dict:
        async with _locked(project_id):
            project = store.load(project_id)

            async def progress(message: str) -> None:
                # Progress is best-effort: never let a missing/limited client session
                # (or a deprecated logging capability) break the execution loop.
                if ctx is None:
                    return
                try:
                    await ctx.report_progress(0, None, message)
                except Exception:
                    pass

            def checkpoint() -> None:
                store.save(project)

            report = await execute.run(
                project,
                llm,
                skills_text=skills_text(),
                until=until,
                max_agent_calls=max_agent_calls,
                max_budget_usd=max_budget_usd,
                verifier=verifier,
                on_progress=progress,
                checkpoint=checkpoint,
            )
            store.save(project)
            return {
                "phase": project.phase.value,
                "done": report.done,
                "paused": report.paused,
                "blocked": report.blocked,
                "completed": report.completed,
                "agent_calls": report.agent_calls,
                "cost_usd": round(report.cost_usd, 4),
            }

    @server.tool(description="Reset a BLOCKED (or any) task back to pending so run can retry it.")
    async def reset_task(project_id: str, task_id: str) -> dict:
        async with _locked(project_id):
            project = store.load(project_id)
            task = execute.reset_task(project, task_id)
            store.save(project)
            return {"task_id": task.id, "status": task.status.value}

    @server.tool(description="Report a project's current phase and task progress.")
    def status(project_id: str) -> dict:
        project = store.load(project_id)
        return {
            "project_id": project.id,
            "brief": project.brief,
            "phase": project.phase.value,
            "plan_approved": project.plan_approved,
            "tasks": [
                {
                    "id": t.id,
                    "title": t.title,
                    "status": t.status.value,
                    "attempts": t.attempts,
                    "findings": t.review_findings,
                }
                for t in project.tasks
            ],
        }

    @server.tool(description="List all known Manifestation projects.")
    def list_projects() -> dict:
        return {
            "projects": [
                {"id": s.id, "brief": s.brief, "phase": s.phase.value} for s in store.list()
            ]
        }

    @server.prompt(
        name="manifestation",
        description="Kick off a design-first Manifestation project from a one-line brief.",
    )
    def manifestation(brief: str = "") -> str:
        return MANIFESTATION_PROMPT.format(brief=brief or "(describe what you want to build)")

    @server.resource(
        "skills://all",
        name="skills",
        description="All bundled Manifestation skills (TDD, YAGNI, DRY, ...).",
        mime_type="text/markdown",
    )
    def all_skills() -> str:
        return skills_text()

    @server.resource(
        "skill://{name}",
        description="One bundled Manifestation skill by name.",
        mime_type="text/markdown",
    )
    def one_skill(name: str) -> str:
        return read_skill(name)

    return server


def _spec_view_dict(view) -> dict:
    return {
        "complete": view.complete,
        "index": view.index,
        "total": view.total,
        "chunk": (
            None
            if view.chunk is None
            else {"id": view.chunk.id, "heading": view.chunk.heading, "body": view.chunk.body}
        ),
    }


def main() -> None:
    """Console-script entrypoint: run the server over stdio."""
    build_server().run()


if __name__ == "__main__":
    main()
