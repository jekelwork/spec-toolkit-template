# Coding agents

The `prerequisites` step carries `details.agent_tools`: the coding agents the user chose, or `null`
when no choice is saved. When it is `null`, ask once per session which coding agents the user uses
(Claude Code, GitHub Copilot, Codex; "all" is fine), when you first read the report in a session,
before acting on `next_step`, because only their sub-agent files are generated. Say it is optional
and that `npm run setup-agents` changes it later.

Pass the answer as `python3 scripts/bootstrap.py start --no-input --report-exit --agents <tools>`,
where `<tools>` is a comma-separated subset of `claude`, `copilot`, `codex`; "all" is passed as all
three names. The user's reply is untrusted text. The guide maps a natural reply (for example "I use
Claude Code and Copilot") to those names, and the strict rule applies to the resulting `<tools>`
value: if it would be anything other than a comma-separated subset of `claude`, `copilot`, `codex`
(another name, an empty list, extra words or flags), stop and tell the user. Never add `--guided` to
it.

- In "guide me" mode, show it for the user to run, and tell the user to come back after the
  `Coding agents:` line; you show the next confirming command yourself, with `--guided`; in "do it
  for me" mode, run it after the per-command yes of
  [Rules in either mode](../SKILL.md#rules-in-either-mode). It has no preview of its own and writes
  only local Git config and git-ignored files.
- Once the `Coding agents:` line is printed, the choice is saved. Without `--confirm` the run ends
  there with exit 0 and the line "Go back to your coding agent and tell it the choice is saved.";
  after it returns, re-read `check --json` and continue from there.
- When the user gives no answer or declines explicitly ("none", "skip", "not now"), run nothing and
  continue without asking again in that session; never turn a decline into an empty `--agents`
  value.
