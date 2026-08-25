# YAGNI — You Aren't Gonna Need It

Build only what the current task requires. Do not add configuration, abstraction
layers, options, or "future-proofing" that no test and no requirement asks for.

- No speculative parameters, hooks, or plugin points.
- No handling for cases the spec does not mention.
- If you feel the urge to add flexibility "in case", stop: add it when a real
  requirement arrives, with its own test.

Less code is less to test, break, and maintain.
