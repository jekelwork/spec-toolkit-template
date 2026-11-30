# Board

## Board settings

When `board_workflows` is `manual`, guide the user through enabling the board's built-in "Pull
request linked to issue" workflow in the board's Workflows and setting its Status to `In review`
([why](../../../../docs/bootstrap.md#github-settings)). This is a web setting, so the user does it.
Never ask the user to change "Auto-add sub-issues to project".

When `board_workflows` is `done`, the check has only seen that the workflow is on (the step's title
says "check that it sets Status to In review (the API cannot read it)"). A new board turns it on with
Status `In progress`, so `done` does not mean nothing is left to do there: once, in your first
message after the GitHub settings are applied, ask the user to open the board's Workflows and check
that "Pull request linked to issue" sets Status to `In review`. The engine prints it after
`Done: github_settings: …`, not in the preview: a new board has no `In review` option before the
settings are applied, so raise this check only after the GitHub settings are applied. Name the board
workflow check once, not again at the merge step or in the completion summary.

## Board token

The `board_credential` step is optional; the bootstrap works without it, so offer to skip it and
carry on. Ask the credential question on its own, as a choice, when the engine first reports it
(the note `start` prints after `Done: github_settings: …`, or `check --json` when `github_settings`
was done earlier; not before). Use your agent's structured-question tool, when it has one, with the
options "Set up a credential now" or "Skip and continue". Then describe the next step only after
the answer; do not put the next step, the pull request or its review in the same message. If the user wants board sync, explain which
credential fits from [Board credentials](../../../../docs/bootstrap.md#board-credentials).

- The classic token (the secret `PROJECT_BOARD_TOKEN`) needs the scopes `project`, plus `repo` for a
  private repository or `public_repo` for a public one, and a set expiry.
- The App needs the secrets `PROJECT_BOARD_APP_PRIVATE_KEY` together with `PROJECT_STATUS_APP_ID`
  (an identifier, but still set by the user).
- The user creates the credential and must set every one of these secrets themselves, in a separate
  terminal window or on the repository's Settings → Secrets and variables → Actions page (or the
  organization's secrets page) on GitHub's web page.
- For the token the engine supplies the command: the `board_credential` step's `action.command`,
  which names the repository and prompts for the value. Show that command to the user for a separate
  terminal window and never build it yourself. Give the user only the instruction, not the reason.
  This reason is a rule for you, not text for the user: it is never set through your shell or a
  prefix that runs it there such as Claude Code's `!`, because the prompting form (`gh secret set
  PROJECT_BOARD_TOKEN` with no body option or input redirection) reads empty input without a
  terminal and sets an empty secret, which the check then reports as configured.
- Never ask for a value or the path of a key file, never open, read or list a key file, and never
  run gh secret set yourself.

Confirm only from secret names. Run `check --json` again and read `details.secrets`: it covers
organization-level secrets when the engine can read them (the step's summary says so when it cannot)
and both App secret names. The user's `gh secret list` (or `gh secret list --org ORG` for an
organization's secrets) is only a cross-check. Secret values are never read, printed or passed to any
command. The step is done when its state is `done` and `details.secrets` names the credential; one
App secret alone leaves it `optional`.
