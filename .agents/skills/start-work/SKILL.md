---
name: start-work
description: Start work on an issue. Use before creating a branch, filing a typed issue (CHORE, CI, DOCS, FIX, REFACTOR, SPEC, TEST), starting a Phase or spec-and-plan branch, moving an issue to In Progress, or implementing a Phase or its next task. Covers the start_work.py command, the Blast radius block, escalation, the collision recheck and the Phase issue comment.
---

# Start work

Run the roadmap checks first: `roadmap-dependency-check` before implementing, `roadmap-entry-check`
before specifying. This skill covers the rest of starting. Every item below is a rule; the checks
that enforce part of it are named in `docs/rule-map.md`.

## Before the branch

- **Start new work with `python3 scripts/start_work.py <issue>`.** It
  ([usage](../../../scripts/README.md#start_workpy)) takes the number of a Phase issue, a
  spec-and-plan planning issue or a typed issue, checks the rules below, pulls `main`, creates the
  linked branch and a sibling worktree (`--here` uses this checkout), runs the collision recheck
  and assigns you. When a rule is broken it stops before changing anything and names the rule and
  the fix: apply the fix and run it again; never create the branch by hand to get past it. Exit 2
  means Git or GitHub failed; its message lists what was already done. Do not edit on `main`:
  start work first.
- **Pass `--acknowledge` only after the person agreed.** For a Phase issue with unfinished
  prerequisites the command lists the blockers and prints the exact option. Ask the person whether
  to start anyway; run it with the option only if they agree, and never to get past the stop
  yourself.
- **Do not move a typed issue onto the board.** The status sync moves Phase and planning issues to In Progress.
- **Continuing on the issue-backed branch is not new work.** For the next `T###` task, or
  implementing right after `tasks.md` was generated on the Phase branch, run `git fetch origin` to
  compare dependency data with `origin/main`, but do not stash or switch to `main`.
- **Work on the branch linked to the issue.** `T###` items have no issues or branches. A roadmap
  item's spec-and-plan branch uses its planning issue, and its Phase 1 branch uses the provisional
  `<ID> · Phase 1: Kickoff — <Epic name>` story, where `tasks.md` is generated. Give
  `start_work.py` that issue's number.

## Work that is not a Spec Kit task

- **Do not invent a task ID.** Repository work that is not a Spec Kit task gets an issue whose title
  starts with `CHORE:`, `CI:`, `DOCS:`, `FIX:`, `REFACTOR:`, `SPEC:` or `TEST:`, and a branch named
  `<github-issue>-<lowercase-type>-<kebab-case-title>`.
- **An agent filing a typed issue writes its Blast radius block with the command.** Run
  `python3 scripts/blast_radius.py issue-block <number> --files <path>... --apply`
  ([usage](../../../scripts/README.md#issue-block)), adding `--route <route>` when
  `project-context.toml` sets a route table, `--in-reach <name>` for each irreversible failure in
  reach and `--contract-change` for a shared-contract change. Choose the route from that table and
  the failures in reach from the project's list of irreversible failures, not from the type prefix;
  when unsure whether a failure is in reach, add it with `--in-reach`, and when unsure whether a
  shared contract changes, add `--contract-change`. Add `--in-reach <name>` for a failure whose
  `paths` cover a file the work creates, because `--files` cannot cite a file that does not exist
  yet. If the command exits 1 saying the issue was
  opened by someone outside the project, file a typed issue owned by the project that links to that
  issue, and write the block there; for any other exit 1, fix the command or the cause the message
  names. If it exits 2 (the body changed, or reading the issue or the open items, or writing the
  issue, failed), run the command again once; if it fails again, show the error to the user.
- **Escalate work that can cause an irreversible failure or changes a shared contract.** Work with an
  irreversible failure in reach, or a shared-contract change, gets a plan and a review by an agent on
  the `critical-review` profile (`code-reviewer` or `security-auditor`) before its branch starts. For
  a typed issue the plan is a `## Plan` section in the issue body giving the approach, the files to
  change, how the change is verified, and how a mistake would be noticed or undone, and the
  review's result is posted as a comment on the issue whose first line is
  `**Critical review:** approve` or `**Critical review:** request changes`; it says only that the
  review ran, its verdict and the findings that do not bear on security (findings that bear on
  security go to the user; see the security rule in `AGENTS.md`). `start_work.py` refuses to create
  the branch until the issue has the `## Plan` section and the latest such comment from a project
  member is `approve`. For a shared-contract change, first suggest a roadmap entry (see
  the "Suggest a roadmap entry" rule in `AGENTS.md`); if the user keeps the typed issue, it gets the `## Plan`
  section. A security problem that is not public is handled as `AGENTS.md` says.
- **After creating a typed-issue branch, recheck for colliding open work.** `python3 scripts/start_work.py`
  runs `python3 scripts/blast_radius.py recheck --issue <number>`
  ([usage](../../../scripts/README.md#recheck)) right after it creates the branch and shows the
  overlaps as warnings; they never block the branch or ask the user to acknowledge anything. If the
  recheck could not run, the command says so and goes on; run it by hand when you can. If you made
  the branch another way, run it yourself. No Git hook runs it.

## Implementing

- **Implement only after the spec-and-plan pull request merged and the user approved.** After
  `speckit-analyze`, report its findings and resolve the CRITICAL ones. Verify the merge with `git`
  and `gh` before starting. Do not require a GitHub Phase sync first: the Phase issues sync after the
  implementation pull request merges. `T###` tasks never become issues (`agent_setup.py check`
  fails when a `taskstoissues` skill or extension is installed).
- **Direct `tasks.md` maintenance is allowed in reviewed implementation pull requests.** Rerun
  `speckit-analyze` after structural edits (Phases, tasks, dependencies), not after checkbox-only or
  wording changes. Mark only the finished task done, and prefer completing a whole phase at once;
  if not, do the tasks that block other tasks first.
- **Between tasks, propose a commit and push the Phase branch once the user approves.** Ask for the
  commit and the push together, showing the files, the commit message and the remote branch; if
  the user approves only the commit, do not push. Propose several commits when a task grows past
  about 10 files or hundreds of lines. Sub-agents never push.
- **When tasks go through `tdd-implementer` without `speckit-implement`, run its hooks yourself.**
  Run the `before_implement` hooks before the first task, and the `after_implement` hooks, in order,
  after the last task of each phase and before the pull request.
- **Never recreate or repair roadmap issues by hand.** CI syncs them and finds them by markers, not
  titles. If an expected planning issue is missing, inspect the latest sync run and its dry-run
  output first; never create a duplicate. Use the `SPEC: <ID> Create and approve spec and plan`
  issue for the spec-and-plan branch before specifying, and the provisional Phase 1 issue for task
  generation and implementation after that pull request merges.

## After the first push of a Phase branch

- **Comment on the Phase issue after the first `tasks.md` push.** Once `speckit-tasks` and
  `speckit-analyze` have finished on the Phase branch, with CRITICAL findings resolved, the user
  approves committing `tasks.md` and pushing the branch. Then add a short comment on the Phase issue
  with what the assignee and the Development panel do not already show: tasks generated and
  analyzed, the number of tasks, and that implementation starts after approval.
- **Do not create or assign GitHub issues for individual `T###` tasks.** When working a whole phase
  in one session, do not mark single tasks completed in GitHub between tasks.
