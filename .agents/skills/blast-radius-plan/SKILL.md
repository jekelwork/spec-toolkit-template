---
name: blast-radius-plan
description: Write the Blast radius section into a feature's plan.md after planning. Use for the blast-radius.plan after_plan hook or when asked to add or refresh that section.
---

# Write the Blast radius section into plan.md

Run this after `speckit-plan`. It is the only step that writes the section, so `plan.md` is never edited by hand.

## Steps

1. Resolve the feature directory (`specs/<feature>`) from the invoking command or, if none, from the current branch and `.specify/feature.json`. Do not guess from directory ordering.
2. Read the `[blast_radius]` section of `project-context.toml`. If it sets a route table, choose the route from the route table by the kind of work the plan describes. If it sets none, leave the route out.
3. The command accepts only files Git already tracks, so list only the existing tracked files the plan expects to change, as repository paths (add `:N-M` for a line range when the plan names one). Do not list files the plan merely reads, and leave out files the plan creates. If nothing is left, list the existing files the new ones are wired into (the index, registry, README or config that will reference them); every new file is linked from somewhere.
4. Judge which irreversible failures are in reach from the project's list (`irreversible_failures` in the same section), not from how big the change looks. Add `--in-reach <name>` for each one. When unsure, add `--in-reach` for it. Add `--in-reach <name>` for a failure whose `paths` cover a file the work creates, because `--files` cannot cite a file that does not exist yet. If the project sets no list, leave `--in-reach` out.
5. Add `--contract-change` when the work changes a shared contract (a CLI, a machine-readable format, a public API). When unsure, add `--contract-change`.
6. Run from the repository root:

   ```bash
   python3 scripts/blast_radius.py plan-section <feature dir> --route <route> --files ... --apply
   ```

   with the `--in-reach` and `--contract-change` options from steps 4 and 5. Leave out `--route` when no route table is set and `--in-reach` when no irreversible-failure list is set; the command exits 1 otherwise. It replaces an existing well-formed section instead of adding a second one.
7. If it exits 1, fix the command or the cause its message names. If it exits 2 (the open items could not be read from GitHub, or `plan.md` could not be read or written), run the command once more; if it fails again, show its error and stop. Never edit the section by hand to get past it.
8. If the section says the work is escalated, the plan gets a review by an agent on the `critical-review` profile (`code-reviewer` or `security-auditor`) before the Phase branch starts. Findings that bear on security go to the user, not into issues or pull requests.
