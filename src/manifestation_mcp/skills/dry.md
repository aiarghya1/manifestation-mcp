# DRY — Don't Repeat Yourself

Before writing new code, search for an existing function, helper, or pattern that
already does it. Reuse it. If you copy-paste and tweak, stop and extract instead.

- One source of truth for each piece of knowledge or behavior.
- Prefer calling existing utilities over re-implementing them.
- But don't over-DRY: two things that merely *look* similar today but change for
  different reasons should stay separate. Couple by meaning, not by coincidence.
