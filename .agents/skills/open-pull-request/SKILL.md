---
name: open-pull-request
description: Prepare and open a pull request. Use before creating or opening any pull request, and when a pull request needs its body, review, issue link or approvals checked. Covers the pr_ready.py check, the final code-reviewer review, filling the template (Door and Rule change lines), moving decided items into the body and linking the issue.
---

# Open a pull request

Do these in order. The checks that enforce part of them are named in `docs/rule-map.md`. The user
approves every commit, push and merge of the branch; this skill never replaces that approval.

## Before the review

- **Before the final review and the pull request, run `python3 scripts/pr_ready.py`.**
  It checks that nothing is uncommitted, that the branch contains `origin/main`, that the remote
  branch equals `HEAD`, and that `scripts/repository_checks.py` (the "Repository tools" job) passes.
  Fix each `FAIL` it prints and run it again. A commit, the `git merge origin/main` it asks for
  (prefer a merge on a branch already pushed; a rebase needs a force push) and a push each need
  the user's approval: ask first and show the method. Commit uncommitted work with approval rather
  than stashing it.
- **Before creating or opening any pull request, run the `code-review-and-quality` skill on the exact final diff, preferably through the `code-reviewer` agent.**
  Fix its Critical and Required findings (passing the work to `tdd-implementer` whenever possible;
  if you believe a finding is wrong, show it to the user with your reasoning instead of fixing it)
  and show its Optional, Nit and FYI findings to the user for a decision. Do not create or open the
  pull request until the review is complete.
- **A changed diff gets a new review.** If the diff changes after review, rerun the review on the
  updated diff, passing the earlier findings so the rerun is a scoped re-review (see the skill's
  "Re-reviewing a revised diff"); every diff change still gets a review.
- **When the user delegated the fixes, follow the delegated limits.** [Delegated review fixes](../../../docs/review-and-approvals.md#delegated-review-fixes)
  sets how many rounds the agent fixes Optional and Nit findings itself; Critical and Required are
  always fixed.
- **The bootstrap pull request has its own review rule.** The `bootstrap-guide` skill covers it
  ([Bootstrap review exception](../../../docs/review-and-approvals.md#bootstrap-review-exception));
  the rule above applies again after the bootstrap.

- **Check the impact of the change before opening the pull request.** Search the repository for
  affected names and behavior (application and infrastructure code, `scripts/`, specs, docs, tests,
  CI, error messages) and update active references, keeping historical records. After renames or
  refactors, check for stale references and orphaned imports or code. For an environment variable,
  check every consumer (runtime code, tests, infrastructure, docs); keep backward compatibility
  where the old behavior was supported or document the break, use a default only when it is safe
  and semantically correct, and fail clearly when required configuration is missing. For
  authentication, authorization and path checks, validate untrusted inputs and use consistent path
  normalization and method handling. For governance text, check a new rule against the existing
  ones for contradictions. Run the relevant tests and checks of the area.

## The pull request

- **Fill the pull request template.** Every pull request body fills `.github/pull_request_template.md`
  (`gh pr create --body` does not load it). The bootstrap pull request is exempt: bootstrap writes
  its body. CI checks that the `Door:` line is filled in; the call is judgment: the door is one-way
  when the diff touches a path of an irreversible failure in `[blast_radius]`, unless the body says
  why that failure is out of reach. Keep security details out of every Merge danger line. See
  [Merge danger](../../../docs/review-and-approvals.md#merge-danger).
- **Fill the Rule change line when the pull request changes a rule.** A change to `AGENTS.md`, an
  agent definition, a skill, `docs/rule-map.md` or a file the rule map names writes `none` for
  wording only, `check - <enforcer>` for a rule a script, CI job, hook or ruleset now enforces, or
  `prose - <why no check can>`. CI checks that the line is filled in; whether a check could enforce
  the rule is judgment.
- **Move decided items out of the issue and into the pull request body.** When the pull request is
  created, move the decided items from the issue's "Open decisions" comment into its body (with
  several pull requests per Phase, only those decided since the previous one), each with its reason,
  and cut the comment down to the items still open with `python3 scripts/open_decisions.py set`
  (an empty file deletes it). Findings that
  bear on security are the exception: they go only to the user, never into the body. Record
  reference-test and pilot verification results in the body, not on the issue.
- **A decision that changes the spec or design goes through the Spec Kit skills first.** Run
  `speckit-clarify` or `speckit-plan` when it is decided, before the final review, and rerun
  `speckit-analyze` if `tasks.md` is affected; the body still records the decision and its reason.
- **Link the issue in the pull request body.** For a non-Phase issue branch, include
  `Closes #<github-issue>`; for a Phase branch, use `Part of #<phase issue>` instead, because a
  Phase pull request is often partial and a closing keyword would close the Phase on merge. The PR
  conventions workflow adds the right line when it is missing; see
  [Linking the issue](../../../docs/review-and-approvals.md#linking-the-issue-in-a-pull-request).
- **A Phase pull request with unfinished prerequisites needs a person to add the `prerequisites-acknowledged` label.**
  Passing `--acknowledge` to `start_work.py` does not waive the **Roadmap prerequisites** check, and
  agents never add the label, even when asked.
- **Approvals come from the branch ruleset.** The count is `[review] required_approvals` in
  `project-context.toml` and the constitution wins if they differ; GitHub records each review on the
  pull request, and nothing is written into spec, plan or task documents. To see who approved a
  change, see [Approvals](../../../docs/review-and-approvals.md#approvals).
