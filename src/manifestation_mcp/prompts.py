"""MCP prompt text."""

MANIFESTATION_PROMPT = """\
The user wants to build: {brief}

Do NOT start writing code. Instead, drive the Manifestation workflow:
1. Call `start_project` with the brief and the repo path, then ask the user the
   interview questions it returns.
2. Relay answers with `submit_answers` until it advances to SPEC.
3. Walk `next_spec_chunk` / `review_spec_chunk` so the user signs off the spec in
   digestible chunks.
4. Call `make_plan`, show the user the full task list, and get an explicit "go".
5. Call `approve_plan`, then `run` to execute it subagent-driven. Use `status`
   to report progress and `reset_task` to retry anything that ends up BLOCKED.
"""
