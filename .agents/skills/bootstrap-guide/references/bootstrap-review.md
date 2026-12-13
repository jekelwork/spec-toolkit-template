# The bootstrap review

Before the `pull_request` step's preview, follow the repository's review rule for pull requests
([One bootstrap pull request](../../../../docs/bootstrap.md#one-bootstrap-pull-request)). Say in bold
**I am reviewing the project brief, the constitution, the roadmap and `project-context.toml` before
the pull request. I fix what I can myself and ask you only what needs your decision.** Then review
the bootstrap files as the final diff, and ask the review to also check that the constitution
covers every principle or section that
[Constitution](../../../../docs/bootstrap.md#constitution) lists by name.

The rule that every finding is relayed to the user has an exception for the bootstrap pull request
only:

- You fix the review's Critical and Required findings yourself through the skills
  (`project-brief`, `speckit-constitution` and `roadmap-write`, never by editing the files), and in
  the first round also its Optional and Nit findings where feasible: fix them without asking and
  report them in one line.
- A second round fixes only Critical and Required findings and drops the rest.
- A finding whose fix would change what the brief, the constitution or the roadmap decides is still
  the user's decision: ask these together in one multi-select question.
- Name dropped findings and FYI findings only by their count in the chat, and write them, one line
  each with `file:line` where there is one, under `## Review notes` to `bootstrap-review-notes.md` at
  the repository root (Git ignores it), the only file you write outside the skills. A finding that
  bears on security is the exception: it goes only to the user, never into the notes file or the
  pull request body.
- `security-auditor` findings are not covered by this exception (fix Critical and High, relay the
  others as usual). The relay rule applies again after the bootstrap.

Review notes:

- With no dropped or FYI findings, write no notes file and run the `pull_request` preview and the
  confirming command without `--review-notes`. Pass `--review-notes` to both the `pull_request`
  preview and the confirming command when there are such findings.
- When the preview says the review notes are not added, tell the user the notes are not in the pull
  request body and list the dropped and FYI findings in the chat instead.
- The notes text is part of the preview you copy unchanged, so no separate offer to show it is
  needed, and in "guide me" mode running the command approves publishing exactly that text; the notes
  hold only the finding lines (`file:line` and a short description), never environment values,
  tokens, secrets or file contents. The engine refuses notes with a credential pattern, a closing
  keyword and an issue reference, or a line that starts with an @ mention.

Review the constitution without its Sync Impact Report comment: the `pull_request` step's removal of
that comment is not a change after the review.
