# Spec-driven workflow

The step order, hooks and roadmap dependency guard, and how tasks become Phase issues.

## Spec Kit workflow best practices

The step order is specify → clarify → plan → tasks → analyze → implement. It is enforced by the hooks in [`.specify/extensions.yml`](../.specify/extensions.yml) and the rules in [`AGENTS.md`](../AGENTS.md); `.specify/workflows/` is not used. Start a roadmap item with one persistent epic, one spec-plan planning issue and one provisional Phase 1 story. Use an issue-backed `spec` branch for the **spec-and-plan pull request**; `tasks.md` is generated afterwards on the Phase 1 implementation branch:

| PR               | Contents                                                                            | Gate                                                                                 |
| ---------------- | ----------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------ |
| 1. Spec and plan | `spec.md`, `plan.md`, `research.md`, `data-model.md`, `contracts/`, `quickstart.md` | Team reviews scope and architecture. Merge to the default branch.                    |

Tasks are generated only after the spec-and-plan PR is merged, on the Phase 1 implementation branch. There is no separate tasks PR or tasks-planning issue: `tasks.md` is reviewed with the Phase 1 implementation PR and can be maintained in later reviewed implementation PRs. Do not add the `combined-spec-pr-approved` label yourself; the repository's hard rule is that spec and plan merge before task generation.

Steps:

1. **Use the synchronized planning issues.** The **Sync Roadmap to GitHub Issues** workflow creates or reconciles a planned entry's Epic, spec-plan planning issue and provisional `<ID> · Phase 1: Kickoff — <Epic name>` story (added to the Project as Planned). The first run is manual with **Apply changes**, after you review its dry-run output; later merges to `main` apply automatically, and pull requests get a dry-run preview comment (set `ROADMAP_SYNC_AUTO_APPLY=false` to make applying manual again). Start the spec-and-plan branch from `SPEC: <ID> Create and approve spec and plan`; provisional Phase 1 is blocked by it. The blocker clears when the sync runs after the spec-and-plan PR merges (automatically, or by a manual apply when automatic apply is off). See the [roadmap item walkthrough](../scripts/README.md#roadmap-item-walkthrough).
2. **Specify** the feature and its user-facing requirements. The mandatory `before_specify` hook `roadmap-entry.check` requires a planned [ROADMAP.md](../ROADMAP.md) entry and an explicit `SPECIFY_FEATURE_DIRECTORY=specs/<roadmap-id>-<slug>`, derived by the agent from the entry, with a matching prefix. It warns about unfinished prerequisites; the blocking dependency check runs before implementation. Never guess the next ID.
3. **Clarify** the generated spec before planning. The mandatory `after_specify` hook runs it (unless the user explicitly skips it for an exploratory spike). Answer questions that could change scope, behavior, acceptance criteria, or design. If important ambiguity is discovered later, clarify the spec and revisit the affected plan decisions.
4. **Review the spec** before planning. Resolve concerns and obtain user approval of the spec before continuing.
5. **Plan** the approved requirements. Keep the roadmap plan-only; GitHub records planning and implementation progress.
6. **Review and merge the spec and plan PR** (PR 1). Run `code-review-and-quality` on the exact final diff before opening the PR and obtain the independent non-author approvals the constitution requires (`[review] required_approvals`) before merging. The roadmap sync refreshes the epic's artifact links after the merge; no per-entry initializer is run.
7. **Generate tasks** from the merged plan on the Phase 1 implementation branch, linked to the provisional Phase 1 issue. The mandatory `before_tasks` hook (`plan-merged.check`) refuses to run unless `spec.md` and `plan.md` are on `origin/main`.
8. **Analyze** after `tasks.md` is complete. Review the read-only report for consistency, coverage, and constitution issues across the spec, plan, and tasks; resolve CRITICAL findings before proceeding. The mandatory `after_tasks` hook runs this step after the initial generation. Rerun it after structural `tasks.md` edits (Phases, tasks, dependencies), not after checkbox-only or wording changes. Once CRITICAL findings are resolved, commit `tasks.md` and push the Phase 1 branch with the user's approval, so others can see the task list.
9. **Review `tasks.md` with the Phase 1 implementation PR**, with the same final-diff review and independent approval gates (keep the constitution's approval count and `[review] required_approvals` equal; if they differ, fix the setting to match the constitution and rerun `bootstrap.py github --apply`). When it merges, the [phase sync workflow](#creating-phase-issues-from-tasks) updates Phase 1 from `tasks.md` and creates the other Phase issues under the epic. Direct `tasks.md` maintenance is allowed in reviewed implementation PRs.
10. **Obtain user approval to implement.** Verify that the spec-and-plan PR is merged. Do not wait for a Phase sync or a separate tasks PR: Phase 1's `tasks.md` is generated on its implementation branch, and GitHub Phase issues synchronize after that PR merges.
11. **Implement from `tasks.md`** on branches linked to the corresponding Phase issues. Update task checkboxes as work changes; each Phase issue tracks a whole Phase, not individual `T###` tasks. Follow the rules in [`AGENTS.md`](../AGENTS.md) and the `start-work` skill. Before implementation, run the mandatory dependency guard; then run `code-review-and-quality` after implementation. Do not write progress statuses back to the roadmap.

See the [end-to-end walkthrough](../scripts/README.md#roadmap-item-walkthrough) for commands and failed-sync recovery.

### What to read

A feature directory (`specs/<id>-<slug>/`) holds several kinds of file, and each role needs only some of them. The example paths are from `specs/001-guided-bootstrap/`. The reading times are rough estimates.

| Role                   | Read                                                                                                                                                                                                                                                                                                                                 | Skip unless needed                                                                                                                                                                       | Rough time             |
| ---------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ---------------------- |
| Stakeholder            | `spec.md`: User Scenarios & Testing (the user stories and their priorities) and Success Criteria                                                                                                                                                                                                                                     | Everything else                                                                                                                                                                          | About 15 minutes       |
| Spec-and-plan reviewer | `spec.md`: Clarifications, User Scenarios & Testing, Requirements; `plan.md`: Summary, Technical Context, Phase split (when present), revision notes (when present), Complexity Tracking and Constitution Check                                                                                                                      | `research.md`, `data-model.md`, `contracts/`, `quickstart.md`, and `plan.md`'s Project Structure (apart from Phase split and revision notes), unless a reviewed decision depends on them | About 30 to 45 minutes |
| Phase implementer      | The Phase's section in `tasks.md`; `plan.md`: Phase split (when present), Technical Context and Project Structure; `spec.md`: the user stories and requirements the Phase's tasks reference; `contracts/` and `data-model.md` for the tasks that touch them; the `research.md` decisions (D1, D2, ...) that the plan or a task cites | The rest of the spec and plan                                                                                                                                                            | Depends on the Phase   |

`tasks.md` exists only after the spec-and-plan PR merges, when the Phase 1 implementation branch generates it. The spec-and-plan reviewer reads the spec and plan in that PR; the implementer reads them again only for the parts their tasks touch.

### Creating Phase issues from tasks

The **Sync Phase Issues** workflow ([sync-phase-issues.yml](../.github/workflows/sync-phase-issues.yml)) runs automatically when a merged PR changes `specs/<feature>/tasks.md`; no manual sync is needed for the normal path.

- It runs `scripts/sync-task-issues.py --roadmap-only --apply` for each changed feature. Each Phase in `tasks.md` becomes a `Story` issue under the epic, titled and described from `tasks.md`; the provisional Phase 1 created by roadmap sync is updated when `tasks.md` first appears. All Phase issues are added to the configured GitHub Project as Planned, including cards currently in Backlog. **No issues are created for `T###` tasks**: task IDs stay stable in `tasks.md` and inline "(depends on T###)" text only orders implementation.
- Phase numbers are immutable identities and retired numbers cannot be reused. A removed Phase that is still Planned is closed as not planned and does not block the epic. If a removed Phase is In progress, In review or Done, sync stops with an actionable message instead of closing or reusing it.
- A retired Phase's card leaves the Project board (the issue stays closed as not planned).
- A Phase closes when all its tasks are checked, and later unchecked or new work reopens it. If a roadmap entry is deferred or needs information, its Phase issues are paused as not planned and reopened if the entry returns to planned; abandoned or retired Phases are not reopened. The epic closes only when the spec-plan issue is closed as completed and every currently defined Phase is complete; it reopens automatically if incomplete Phase work returns. Completion is recorded on GitHub, not as a roadmap progress status.
- Phase status follows its work: a phase branch means In progress, an open PR from the phase branch (or one that closes the Phase) means In review, a completed issue means Done, a paused Phase (deferred or needs-info) means Backlog, and a retired Phase (any other Phase closed as not planned, including by hand) leaves the board. Reopened issues leave Done or Backlog and return to the status indicated by their branch/PR state, or Planned.
- The workflow uses the workflow-scoped `GITHUB_TOKEN` with `contents: read`, `issues: write` and `pull-requests: read`. Optional Project updates use a board credential (see the next bullets) and are skipped if none is configured. The `Epic`, `Story` and `Planning` labels are used.
- Roadmap and Phase sync ignore marker issues opened by untrusted authors. An issue is trusted when its author is the owner, a member or a collaborator, when the author is a bot (any login ending in `[bot]`, so every App installed on the repository is trusted), or when it carries an `Epic`, `Story` or `Planning` label (setting a label needs triage rights).
- Roadmap sync uses the workflow's `GITHUB_TOKEN` for issues and pull requests. Without a board credential, the workflow reports that board sync was skipped. The `Epic`, `Story`, `Planning`, `needs-info` and `abandoned` labels must exist.
- Board sync uses a credential; none is required: without one, board sync is skipped with a notice and issues still sync. Use the GitHub App secrets (`PROJECT_STATUS_APP_ID`, `PROJECT_BOARD_APP_PRIVATE_KEY`) for an organization board (recommended; a free organization is enough), or your own classic PAT with the `project` scope and `repo` (`public_repo` for a public repository; `read:org` is not needed), stored with `gh secret set PROJECT_BOARD_TOKEN`: the supported fallback, and the only option for a board owned by a personal account, which a GitHub App cannot reach. The board stays owned by the repository owner. Anyone with push access can read repository secrets, so they could act as you with a personal token; teams that rely on required reviews should use the App or a dedicated machine account instead. The board App wins over `PROJECT_BOARD_TOKEN` if both are set. See [Board credentials](bootstrap.md#board-credentials).
- Repository reads use the workflow's `GITHUB_TOKEN`, so the App needs only Issues: read plus organization Projects: write. See [sync-project-status.py](../scripts/README.md#sync-project-statuspy) for view setup and behavior.
- Configure `github_project.owner` and `github_project.number` in [project-context.toml](../project-context.toml) for the target board. The roadmap, Phase sync and status workflows and agents share these settings; repositories created from a template must configure their own values. The board credentials require the Project owner to match the repository owner (case-insensitive); cross-owner Projects are not supported. Local `--project-owner` and `--project-number` options override the corresponding TOML settings.
- Phase status `In review` means an open PR exists for the Phase (from its phase branch, or closing it), including draft PRs; Phase PRs use `Part of #<phase issue>` and the Phase sync, not the merge, closes the Phase once every task is checked. Keep the built-in "Pull request linked to issue" workflow enabled with Status = `In review` so Planning issues retain automatic review-status updates; see the [board setup guidance](../scripts/README.md#sync-project-statuspy).
- An Epic's status follows its spec-plan issue and Phases: `In review` while one of them has an open PR, `In progress` once one has a branch or is completed, `Done` when the Epic closes (`Backlog` when closed as not planned), and otherwise unchanged; see [sync-project-status.py](../scripts/README.md#sync-project-statuspy).
- A daily scheduled reconciliation previews missed Phase syncs for roadmap-managed features with `tasks.md`. It applies only after the repository variable `PHASE_SYNC_AUTO_APPLY` is explicitly set to `true`; manual runs also default to preview and require checking **Apply changes**. For recovery or backfills, run the workflow manually from the Actions tab on `main`, optionally giving a roadmap-managed `feature` such as `specs/008-example-feature`; with no feature it processes every roadmap-managed feature. Then confirm synchronization with `--check`.
- Issue changes made with `GITHUB_TOKEN` do not trigger the separate Project-status workflow. After a Phase closes or reopens, its board status may remain stale until the next daily status reconciliation (05:17 UTC).

For initialization, manual sync commands, setup and recovery details, see [scripts/README.md](../scripts/README.md).

### Roadmap

[ROADMAP.md](../ROADMAP.md) holds the plan: scope, order, dependencies and plan statuses (`undecided`, `needs-info`, `planned`, `deferred`, `abandoned`). Its format is documented in [docs/roadmap-format.md](roadmap-format.md) and validated by `python3 scripts/check_roadmap.py`. A repository fresh from the template has no `ROADMAP.md` yet; until bootstrap creates it (see `docs/bootstrap.md`) the roadmap checks print "Not initialized yet" and pass, and after that a missing roadmap fails. GitHub holds progress. Run `python3 scripts/roadmap_status.py` for a live table or add `--json` for machine-readable rows. `--id NNN --json` evaluates prerequisites (exit 0 ready, 1 blocked, 2 error). Historical progress notes are snapshots, not dependency evidence.

| Skill                      | When                                                                                                              | Behavior                                                                                             |
| -------------------------- | ----------------------------------------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------- |
| `/roadmap-write`           | After a constitution discussion or when the user requests a roadmap edit                                         | The only skill that edits `ROADMAP.md`; preserves history and uses plan statuses only                |
| `/roadmap-entry-check`     | Before specifying a feature                                                                                       | Requires a planned entry and matching explicit `SPECIFY_FEATURE_DIRECTORY`; blockers are warnings   |
| `/roadmap-dependency-check`| Before implementation and direct roadmap work                                                                    | Reads live GitHub Epic completion; blocks unfinished prerequisites unless the user acknowledges them |

Progress changes belong on GitHub, not in roadmap status-update PRs. Spec directory prefixes match their roadmap entry IDs; the spec's `Input` line names its entry. For example, entry 008 uses `SPECIFY_FEATURE_DIRECTORY=specs/008-example-feature`.

### Hooks and enforcement

The hooks are defined in [`.specify/extensions.yml`](../.specify/extensions.yml). Agents executing the `speckit-*` skills read this file and run the hooks for their step. This is agent-executed skill guidance, not CI or automatic interception of direct CLI commands, and hooks do not fire when `specs/` files are edited by hand.

| Event                               | Hook (in order)                                                                                   | Mandatory                         |
| ----------------------------------- | ------------------------------------------------------------------------------------------------- | --------------------------------- |
| `after_constitution`                | `roadmap.write`                                                                                  | No                                |
| `before_specify`                    | `roadmap-entry.check`                                                                            | Yes                               |
| `after_specify`                     | `speckit.clarify`                                                                                 | Yes (skippable for a spike)       |
| `after_clarify`                     | `clarify-record.ensure`                                                                           | Yes                               |
| `after_plan`                        | `blast-radius.plan`                                                                              | Yes                               |
| `before_tasks`                      | `plan-merged.check`                                                                              | Yes                               |
| `after_tasks`                       | `speckit.analyze`                                                                                | Yes                               |
| `before_implement`                  | `roadmap-dependency.check`                                                                        | Yes                               |
| `after_implement`                   | `code-review-and-quality`                                                                         | Yes                               |

The main session owns the three roadmap hooks; `tdd-implementer` skips them and lists them as deferred. The entry check warns about blockers before specifying; the dependency guard blocks before implementation unless the user explicitly acknowledges the exact blocker set. When tasks are implemented through `tdd-implementer` without `/speckit-implement`, the main session runs the `before_implement` and `after_implement` hooks itself. Agents end every Spec Kit step with a `Hooks run: <hook>: <ran|skipped|failed>, ...` line so a skipped or failed hook is visible, and stop when a hook fails.

How this is enforced:

- **Agents:** the hooks above, and the hard rules in [`AGENTS.md`](../AGENTS.md).
- **CI:** the [Spec PR phases workflow](../.github/workflows/spec-pr-phases.yml) fails a pull request that adds a new `tasks.md` while also changing that feature's `spec.md` or `plan.md`, or whose feature does not yet have `spec.md` and `plan.md` on the base branch, unless it carries the `combined-spec-pr-approved` label. A renamed or copied file counts as new at its path. So a renamed feature folder must pass the checks for a new plan below, and the label does not waive them. If the folder has a `tasks.md`, it also needs the label or a separate spec-and-plan pull request. Create the label once (`gh label create combined-spec-pr-approved`) and require the **Spec and plan merge before tasks** check in the `main` branch ruleset (see [Repository rulesets](ci-and-conventions.md#repository-rulesets)) so it cannot be bypassed.
- **More checks:** the same workflow fails a pull request in three more cases. Clarify is recorded in `spec.md`: a new `plan.md` needs a `## Clarifications` section in its `spec.md` (`check_spec_pr_phases.py clarify-recorded`; the `clarify-record.ensure` hook adds one when clarify asked nothing, or a spike line with `--spike`). A plan has a well formed `## Blast radius` section (`blast-radius-section`): CI checks a new `plan.md`, and a changed one whose version on the base branch has the section. A test task comes before its implementation task in each user-story Phase of a changed `tasks.md` (`scripts/check_tasks_order.py`). Outside CI, `agent_setup.py check` keeps the mandatory hooks mandatory (present, enabled, not optional, no `condition`) and fails when a `taskstoissues` skill or extension is installed. Usage: [scripts/README.md](../scripts/README.md#check_spec_pr_phasespy).
- **Roadmap CI gate:** [`.github/workflows/roadmap-gate.yml`](../.github/workflows/roadmap-gate.yml) checks Phase implementation pull requests using trusted base-branch code and live prerequisite status. The `prerequisites-acknowledged` label is human-only and waives only reported known blockers; it cannot bypass invalid data or ambiguous identity. The gate rejects the label when it cannot verify that a human user applied it (a bot account, a GitHub App, or an undeterminable actor). The pull request's label events are authoritative; the triggering `labeled` payload from a user is used only while those events do not yet show the labeling. If the gate says the actor cannot be verified, re-run the job. Agents acting through a user's token must still never apply it. After this workflow is merged, ask a repository admin to create the label and add the **Roadmap prerequisites** job to the `main` ruleset's required checks. Neither setting is changed by repository automation.

Clarification is a standard pre-planning check, but it should focus on material unknowns rather than implementation details or preferences that do not affect the outcome. For an explicitly exploratory spike, the user may decide to skip it, with the understanding that unresolved assumptions increase downstream rework risk.

Run `/speckit-converge` after implementing the current task set and before merging the final implementation PR. It checks the code against the spec, plan, and tasks; if it appends remaining work, review the new tasks and include them in a reviewed implementation PR (rerun `speckit-analyze` if Phases or dependencies changed). When that PR merges, the phase sync updates or creates the affected Phase issues. Implement the new tasks and run converge again; if no gaps remain, it leaves `tasks.md` unchanged.

### Blast radius report

The Blast radius report shows which other open work touches the same files, which irreversible
failures of the project are in reach, and whether the work needs a stronger review. It is written
by [`scripts/blast_radius.py`](../scripts/README.md#blast_radiuspy) in three places:

- **`plan.md`:** after every `speckit-plan`, the mandatory `blast-radius.plan` hook runs the
  [`blast-radius-plan`](../.agents/skills/blast-radius-plan/SKILL.md) skill, which writes a
  `## Blast radius` section with `blast_radius.py plan-section` ([usage](../scripts/README.md#plan-section)).
  The spec-and-plan pull request is the last point where the answer can still change the design.
- **Typed issues:** the agent that files a typed issue writes a Blast radius block into its body
  with `blast_radius.py issue-block` ([usage](../scripts/README.md#issue-block)).
- **Branch start:** the dependency guard runs `recheck --feature`, and an agent runs
  `recheck --issue` right after creating a typed-issue branch ([usage](../scripts/README.md#recheck)).

Each report lists the files the work expects to change, the route and its review profile, the
irreversible failures in reach (named in its first line, or a line saying none is), the overlaps
with other open work, and a hidden provenance line giving the route, the profile and how much was
compared. Overlaps are warnings: they never block a branch and need no acknowledgement.

Escalation: when an irreversible failure is in reach or a shared contract changes, the work needs a
plan and a review by an agent on the `critical-review` profile before its implementation branch
starts. For a feature, the plan is `plan.md` and the review comes before the Phase branch; for a
typed issue, the plan is a `## Plan` section in the issue body.

### Roadmap dependency guard

Before starting or resuming a roadmap feature, spec, phase, or task, the
[`roadmap-dependency-check`](../.agents/skills/roadmap-dependency-check/SKILL.md)
skill checks every prerequisite before branch creation, issue status changes,
or implementation agents. The mandatory Spec Kit hooks are additional checks;
direct issue and task requests use the same guard. Ordinary dependencies are
satisfied only by a unique roadmap Epic closed as completed on GitHub;
missing or open Epics and those closed as not planned remain unsatisfied. The
guard reads `scripts/roadmap_status.py --id NNN --json`, not plan statuses or board Status.
A narrower milestone requires
verified evidence. Invalid, stale, or ambiguous dependency data stops work and
cannot be overridden.
After the dependency result, the skill also runs
`python3 scripts/blast_radius.py recheck --feature <feature dir>` and
shows other open work that touches the same files as a warning. The
warning is never a blocker and needs no acknowledgement; if the recheck
could not run, the skill says so and the check goes on
([usage](../scripts/README.md#recheck)).
If the skill is unavailable after updating the repository, reload or restart
the agent session and confirm it is available before starting work; do not
skip the guard.
