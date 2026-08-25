# Debugging Systematically

Don't guess-and-check. Work the problem:

1. **Reproduce** it reliably with the smallest possible case — ideally a failing
   test.
2. **Observe** the actual behavior. Read the real error and stack trace; add
   logging or print the intermediate state. Don't theorize past the evidence.
3. **Locate** by bisection: narrow where correct state becomes wrong.
4. **Form one hypothesis**, make one change to test it, and re-run.
5. **Fix**, then keep the reproducing test as a regression guard.

If two changes go in at once and it works, you don't know which fixed it. Change
one thing at a time.
