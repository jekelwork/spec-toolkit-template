# The completion summary

When the bootstrap is complete, after the **BOOTSTRAP IS COMPLETE** line and `result`, say in this
order:

1. A line saying that the project brief, the constitution and the roadmap can be changed at any
   time, before the `Next:` line, with the skill calls indented under it (a slash before the skill
   name in Claude Code and Copilot, a dollar sign in Codex): `/project-brief <change>`,
   `/speckit-constitution <change>` and `/roadmap-write <change>`.
2. Then name the board workflow check only if you have not named it yet (see
   [Board settings](board.md#board-settings)).
3. The `Next:` line. It must ask only to run `/speckit-specify` ($speckit-specify in Codex) for
   entry 001 on its SPEC issue branch. The agent derives the feature directory from the roadmap
   entry (`specs/<id>-<slug>`), so do not ask the user to set `SPECIFY_FEATURE_DIRECTORY` or to run
   the entry check: you supply the directory and the entry check runs as that step's hook.

The layout, in Claude Code and Copilot (use `$` instead of `/` in Codex):

```text
The project brief, the constitution and the roadmap can be changed at any time:
  /project-brief <change>
  /speckit-constitution <change>
  /roadmap-write <change>

Next: run /speckit-specify for entry 001 on its SPEC issue branch.
```
