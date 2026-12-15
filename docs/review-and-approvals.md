# Review, approvals and decision records

Reference detail for the pull request rules in [`AGENTS.md`](../AGENTS.md) and the `open-pull-request` skill (`.agents/skills/open-pull-request/SKILL.md`). The judgment rules stay there.

## Approvals

- **Approvals are enforced by the branch ruleset** with the count from `[review] required_approvals` in `project-context.toml` (required, with no implicit default; 0 is valid only where the constitution allows a solo project). The constitution sets the count; `required_approvals` mirrors it, and the constitution wins if they differ. GitHub records each review (reviewer, state, reviewed commit, time) on the pull request; nothing is written into spec, plan or task documents.
- **To see who approved a change,** find its pull request (the merge commit names it) and run `gh pr view <n> --json reviews --jq '.reviews[] | "\(.author.login) \(.state) \(.commit.oid[0:7]) \(.submittedAt)"'`. Count only reviews whose state is `APPROVED` and whose author is not the PR author.

## Bootstrap review exception

`AGENTS.md` says that every review finding is relayed to the user. There is one exception, for the
bootstrap pull request only (the one the `pull_request` step of `bootstrap.py start` opens, see
[One bootstrap pull request](bootstrap.md#one-bootstrap-pull-request)), so that the user is not
handed a list of findings to decide on a first project brief, constitution and roadmap:

- The agent fixes the review's Critical and Required findings itself through the skills
  (`project-brief` for the brief, `speckit-constitution` for the constitution, `roadmap-write` for
  the roadmap), and in the first
  round also its Optional and Nit findings where feasible, without asking, and reports them in one
  line.
- A second round fixes only Critical and Required findings and drops the rest.
- A finding whose fix would change what the brief, the constitution or the roadmap decides is still
  asked of the user, together in one multi-select question: those decisions stay with the user.
- No other finding is handed to the user to decide (a finding that bears on security goes to the
  user): dropped and FYI findings are counted in the chat and listed in the pull request body. The
  agent writes them, one line each under
  `## Review notes`, to
  `bootstrap-review-notes.md` at the repository root (the only file it writes outside the skills;
  Git ignores it) and passes `--review-notes` to the `pull_request` step. With none of them, there
  is no notes file and no flag.
- `security-auditor` findings are not covered by this exception: Critical and High findings are
  fixed and the others relayed as usual.
- A finding that bears on security is never listed in the review notes or the pull request body: it
  goes only to the user (see the security rule in `AGENTS.md`).
- The rule that every finding is relayed to the user applies again after the bootstrap, for every
  other pull request.

## Delegated review fixes

When the user explicitly tells the agent to fix review findings without asking (for a change or for
the session), the agent fixes `code-reviewer` findings, within these limits
(fixing work still goes to `tdd-implementer` whenever possible):

- **Critical and Required:** always fixed; re-review until none remain.
- **Optional:** fixed in review rounds 1–3; from round 4 on, left to the user.
- **Nit:** fixed only when clearly useful, and only in rounds 1–2; from round 3 on, left to the
  user.
- An Optional or Nit finding the agent does not fix goes to the issue's
  ["Open decisions" comment](#keeping-the-open-decisions-comment) with a one-line reason, and to
  the pull request body when it opens; nothing is dismissed silently. A finding that bears on
  security goes only to the user, and stays out of issues and pull requests until its fix is merged
  on `main` (see the security rule in `AGENTS.md`); when unsure whether a finding
  bears on security, treat it as one. A security finding that the constitution's Merge Gates
  require fixed and the maintainer rejects is recorded in the pull request only as rejected, with
  the reason held by the maintainer (see the security rule in `AGENTS.md`). FYI findings are relayed as usual.
- A finding the agent believes is wrong is shown to the user with its reasoning; a Critical or
  Required one blocks the pull request until the user decides.
- A round is one review of the diff: the first review, then each scoped re-review ("Re-reviewing
  a revised diff" in the `code-review-and-quality` skill), which opens no new Optional or Nit items
  on code it already approved.
- Delegating fixes does not approve commits, pushes or pull requests; they still need the user's
  approval.
- `security-auditor` findings and the bootstrap pull request
  ([Bootstrap review exception](#bootstrap-review-exception)) are not covered.

## Linking the issue in a pull request

For a non-Phase issue branch, the body includes `Closes #<github-issue>`. For a Phase branch it uses `Part of #<phase issue>` instead, because a Phase PR is often partial and a closing keyword would close the Phase on merge. The Phase sync closes a Phase when all its tasks are checked and reopens it when unchecked tasks remain. The PR conventions workflow derives the issue from the validated branch name and adds the right line when it is missing (it leaves a closing keyword the author wrote on a Phase PR alone, because the Phase sync reopens an incomplete Phase).

## Merge danger

Every pull request body fills [the pull request template](../.github/pull_request_template.md): Summary, Evidence, Merge danger, Decisions and Review. The Merge danger section tells the reviewer where to slow down, as a claim they can disagree with:

- **Door.** A two-way door is cheap to walk back: a revert undoes it. A one-way door is not: it deletes data, publishes something others copy, writes to a real repository, or changes a contract others already depend on. Skim a two-way door with a small blast radius; read a one-way door slowly.
- **The project's list decides the default.** The door is one-way when the diff touches a path of an irreversible failure in `[blast_radius]` of `project-context.toml`, unless the body says why that failure is out of reach (for example, only its tests changed). The line repeats the failures named in the issue's Blast radius block or the `plan.md` section, and says when the diff went beyond the files named there. Without a `[blast_radius]` section, write "none configured" and judge the door by the definition above.
- **Doors that look two-way but are not.** A revert does not undo issues a sync already created, a ruleset already applied to a repository, a file new projects already copied from the template, or a format others already read.
- **Blast radius.** What breaks if the change is wrong, and who would notice.
- **The author's call is checked.** `code-reviewer` makes its own door call on the final diff; the caller shows a disagreement to the user.
- **Rule change.** A pull request that changes `AGENTS.md`, an agent definition, a skill that Spec Kit did not generate, `docs/rule-map.md` or a file named in the Where column of `docs/rule-map.md` (read from the base commit) fills `**Rule change:** none | check - <enforcer> | prose - <why no check can enforce it>`: `none` for wording only, `check` with the script, CI job, hook or ruleset that enforces the new or changed rule, `prose` with why no check can. Text after the dash is required, and `<...>` placeholders fail. Other pull requests skip it.
- **Security.** Security details stay out of every Merge danger line, as they stay out of the rest of the pull request (see the security rule in `AGENTS.md`).

The **Validate branch and link issue** check (`pr_conventions.py check-merge-danger`) fails until the body has a `Door:` line whose first word is `one-way` or `two-way`, outside comments and code blocks (`**Door:** two-way`, `Door: one-way` and `- **Door**: two-way` all count); text may follow after a dash. A `<!--` hides the text after it, up to the next `-->` or the end of the body, even inside inline code or a code block. Write it another way, such as the words "an HTML comment opener"; for inline code the error gives this hint. It runs on every pull request except the bootstrap pull request, whose body bootstrap writes, and checks again when the body is edited. It checks only that the call is made; whether the call is right is the reviewer's judgment.

The **Validate branch and link issue** job also runs `pr_conventions.py check-rule-change` after the Door step, and it runs unless the workflow is cancelled (`!cancelled()`), so a failed door check does not hide it. It fails when a pull request that changes a rule file (see Rule change above) has no filled `Rule change:` line, and fails closed when not every changed file could be read (the files API lists at most 3000). The bootstrap pull request is exempt, but only while the base commit has no constitution (`.specify/memory/constitution.md`): the bootstrap pull request is the one that adds it, so a branch named like the bootstrap branch is checked once the base is bootstrapped, by the Door check as well. `none` is a self-declaration that prompts reviewers, not a control: nothing checks that a change is wording only. Changes to `.prettierignore` or `package*.json` count as changes to the format check, so describe them in the Merge danger section.

## Keeping the "Open decisions" comment

- Write the items to a file and run `python3 scripts/open_decisions.py set <issue> --file ITEMS.md`: it creates the comment or edits it in place, and an empty file deletes it. `show <issue>` prints the items ([usage](../scripts/README.md#open_decisionspy)).
- Write one line per item: a label that says what it is (not only "O2" or "items a–i"), its state (open or decided), and a one-line reason or context.
- When a pull request is created, move the decided items into its body; with several PRs per Phase, move only the items decided since the previous one. Then cut the comment down to the items still open with `set`; when none are left, delete it.
- A decision that changes the spec or design also goes through the Spec Kit skills when it is decided, before the final review (`speckit-clarify` for the spec, `speckit-plan` for the plan; rerun `speckit-analyze` if `tasks.md` is affected). The PR body still records it with its reason.
- Findings that bear on security never go in the comment or the PR body, and stay out of every issue and pull request until their fix is merged on `main`; see the security rule in `AGENTS.md`.
