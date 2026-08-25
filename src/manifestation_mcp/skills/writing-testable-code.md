# Writing Testable Code

Design so behavior can be checked without the world attached.

- **Inject dependencies** (clients, clocks, filesystems) rather than reaching for
  globals — so tests can pass fakes. (This project's `LLMClient` seam is the
  model: everything is testable with `FakeLLMClient`, no network.)
- **Separate pure logic from I/O.** Keep decisions in pure functions; push
  side effects to thin edges.
- **Return values over hidden state.** A function that returns its result is
  easier to assert on than one that mutates something far away.
- Prefer small units with one responsibility.
