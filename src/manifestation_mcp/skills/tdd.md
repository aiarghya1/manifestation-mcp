# Test-Driven Development (true red/green)

1. **Red.** Write the smallest test that expresses the next required behavior.
   Run it. Confirm it fails, and that it fails for the *right reason* (the
   behavior is missing — not a typo or import error).
2. **Green.** Write the minimum production code to make that test pass. Nothing
   more. Run the whole suite; confirm green.
3. **Refactor.** Improve only what you just touched, keeping the suite green.

Never write production code without a failing test demanding it. Never write more
test than you need for the current step. One behavior per cycle.
