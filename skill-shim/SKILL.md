---
name: manifestation
description: >-
  Use at the START of any request to build, implement, create, or add a feature,
  app, script, service, or tool — before writing any code. Engages a design-first
  workflow (interview → spec → TDD plan → subagent-driven execution) via the
  manifestation MCP server. Trigger on "build", "implement", "create", "add a
  feature", "write an app", or similar construction requests.
---

# Manifestation: be design-first

When the user asks you to build something, do **not** start writing code. Drive
the `manifestation` MCP server instead:

1. Call the `start_project` tool with the user's brief and the repo path. Ask the
   user the interview questions it returns. Do not code yet.
2. Relay their answers with `submit_answers`. Repeat until it advances to SPEC.
3. Show the spec one chunk at a time with `next_spec_chunk`, and record the
   user's approve/revise decisions with `review_spec_chunk` until finalized.
4. Call `make_plan`, show the full task list, and get an explicit "go".
5. Call `approve_plan`, then `run` to execute the plan subagent-driven
   (implementer → reviewer → gate). Use `status` to report progress and
   `reset_task` to retry a BLOCKED task.

If the `manifestation` MCP tools are not available, tell the user to add the server
(see the project README) rather than falling back to writing code immediately.
