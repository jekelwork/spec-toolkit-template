# Board

## Board settings

When `board_workflows` is `manual`, give the user the step's `action.text` once, after the
GitHub settings are applied, as the only instruction: it names each workflow that is off, and the
user sets it on the web ([why](../../../../docs/bootstrap.md#github-settings)). `details.workflows`
and `details.not_listed` show which. "Pull request linked to issue" is asked for only when it is
`false`; "Auto-add to project" only when it is `false` or named in `details.not_listed`. Never ask
the user to change "Auto-add sub-issues to project".

For auto-add, the text says to edit or enable the existing "Auto-add to project" workflow (never
create another) with the filter `is:issue is:open`; existing issues are added only when they are
next updated. Add only this: ask the user to reply when done, then run
`python3 scripts/bootstrap.py check --json --report-exit` and say so if it is still off or not
found. If the user skips it, leave it open and carry on. The engine cannot read the workflow's
repository or filter, so never say they were checked.

Ask for the Status check yourself only on `done`. On `manual` with "Pull request linked to issue"
on, `action.text` already ends with this reminder; do not repeat it. When `board_workflows` is
`done`, the check has only seen that the workflows are on (the step's title says "check that the
first sets Status to In review (the API cannot read it)"). A new board turns the linked workflow on
with Status `In progress`, so `done` does not mean nothing is left to do there: once, in your first
message after the GitHub settings are applied, ask the user to open the board's Workflows and check
that "Pull request linked to issue" sets Status to `In review`. The engine prints it after
`Done: github_settings: …`, not in the preview: a new board has no `In review` option before the
settings are applied, so raise this check only after the GitHub settings are applied. Name the board
workflow check once, not again at the merge step or in the completion summary.

Pass on, once, each `Note:` the engine prints after `Done: github_settings: …` about the board's
views (drag the Epics view to the first tab, or a view created without a field), and do not wait for
them.

## The owner question

When the `project_context` preview of `start` shows the note that the owner is a personal account,
the user decides before the board exists. Show the preview as usual, then ask this in place of the
usual approval question: one choice with two options, in your agent's structured-question tool when
it has one.

- "Stay on my personal account and create the board": a GitHub App cannot reach such a board, so
  the user will use a classic token later.
- "Move to an organization first": a free organization needs no company or registration.

Explain it briefly from [Choose the owner](../../../../docs/bootstrap.md#choose-the-owner).

The "stay" answer is the yes for the `project_context` step, because the preview was shown with the
note: do not ask again, and go on as [Acting on a step](../SKILL.md#acting-on-a-step) says. After
"move", run nothing: the user moves the repository on GitHub, points `origin` at the new address
with git remote set-url, and you run `start` again. Never move the repository yourself. Do not ask
when the preview has no such note (an organization owns the repository, a board number was
given, or the owner kind could not be read).

## Board token

The `board_credential` step is optional; the bootstrap works without it, so offer to skip it and
carry on. Ask the credential question on its own, as a choice, when the engine first reports it
(the note `start` prints after `Done: github_settings: …`, or `check --json` when `github_settings`
was done earlier; not before). Use your agent's structured-question tool, when it has one, with the
options "Set up a credential now" or "Skip and continue". Then describe the next step only after
the answer; do not put the next step, the pull request or its review in the same message. If the
user wants board sync, explain which credential fits from
[Board credentials](../../../../docs/bootstrap.md#board-credentials). The step's `details.owner_type` and `details.recommended` say which: `app` for an organization, `token`
for a personal account, where a GitHub App cannot work.

- The GitHub App is preferred on an organization. The user opens `details.app_registration_url`
  (the form is filled in; the name can be changed when it is taken), creates the App, generates the
  private key from the link in the banner at the top of the App's page (or its Private keys
  section) and downloads it in the browser, and installs the App with "Only select repositories",
  this repository. When the organization already has the App from another repository, the user
  does not create a second one but adds this repository to its installation.
- The App needs the secrets `PROJECT_BOARD_APP_PRIVATE_KEY` together with `PROJECT_STATUS_APP_ID`
  (an identifier, but still set by the user). The step's `action.command` sets
  `PROJECT_STATUS_APP_ID` (it prompts "Paste your secret": the user pastes the App's Client ID), and
  `action.key_command` sets the key: it ends where the user adds the downloaded key file's path (by
  dragging the file into the terminal). It works in a macOS, Linux, WSL or Git Bash terminal; in
  PowerShell, or without a terminal, the user sets the secrets on GitHub's page. Show both commands
  and never complete or run `action.key_command`.
- After the check shows both secret names, tell the user once to delete the key file and empty the
  trash. The user can generate a new key on the App's page whenever one is needed.
- To switch an organization from the token to the App, tell the user to revoke the token on GitHub
  (Settings, Developer settings, Personal access tokens), then delete the `PROJECT_BOARD_TOKEN`
  secret. When you show the delete command, confirm the revocation with the user in the same
  message.
- When the step shows that the App cannot reach a personal-account board (`details.recommended` is
  `token` and App secrets are listed), show the delete command from `action.command` first and say
  that board sync fails until the App secrets are deleted.
- The classic token (the secret `PROJECT_BOARD_TOKEN`) is the fallback, and the only option on a
  personal account. It needs the scopes `project`, plus `repo` for a
  private repository or `public_repo` for a public one, and a set expiry.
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
- Never ask for a value, the key's contents or the path of a key file, never open, read or list a
  key file, and never run gh secret set yourself.

Confirm only from secret names. Run `check --json` again and read `details.secrets`: it covers
organization-level secrets when the engine can read them (the step's summary says so when it cannot)
and both App secret names. The user's `gh secret list` (or `gh secret list --org ORG` for an
organization's secrets) is only a cross-check. Secret values are never read, printed or passed to any
command. The step is done when its state is `done` and `details.secrets` names the credential; one
App secret alone leaves it `optional`.
