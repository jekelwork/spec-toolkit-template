---
name: clarify-record
description: Record in spec.md that clarify ran with no questions, or was skipped for a spike. Use for the clarify-record.ensure after_clarify hook or when the user says the work is a spike and clarify is skipped.
---

# Record clarify in spec.md

The plan check needs a `## Clarifications` section in `spec.md`. Clarify writes one when it asks questions; this step adds it when it did not, so `spec.md` is never edited by hand.

## Steps

1. Resolve the feature directory (`specs/<feature>`) from the invoking command or, if none, from the current branch and `.specify/feature.json`. Do not guess from directory ordering.
2. From the repository root run:

   ```bash
   python3 scripts/clarify_record.py specs/<feature> --apply
   ```

   Add `--spike` only when the user said the work is a spike and clarify was skipped; it records `Skipped (spike, per user, <date>)`.
3. The command leaves an existing `## Clarifications` section unchanged, so running it again is safe.
4. If it exits non-zero, show its message and stop. Never edit `spec.md` by hand to get past it.
