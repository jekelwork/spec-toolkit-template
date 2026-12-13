# Decisions that stay with the user

In both modes, never decide on the user's behalf: the repository visibility, the approval count,
the answers to the project questions, the constitution's content and the roadmap's content. Ask the
user for each, and take the approval count's meaning from
[`project-context.toml`](../../../../docs/bootstrap.md#project-contexttoml). Do not offer a value of
your own for the visibility or approval count; explain the options from the docs.

After a skill call, do not ask the user to reply "done", for the project brief as for the
constitution and the roadmap: the skill runs in this chat, so you see when it finishes and go on by
yourself.

## The project brief

- Show the `project_brief` call unchanged, from the step's `steps[].skill_call`, as for the
  constitution and the roadmap; never write or edit a call yourself. Do not write `project-brief.md`
  yourself. If `skill_call` is `null`, `project-context.toml` is not valid yet: tell the user to fix
  it first.
- The interview is not a command, so the mode does not change it: in both modes the user answers
  the `project-brief` skill's questions in this chat. Do not ask the questions yourself.

## The constitution and the roadmap

- Tell the user to run the `speckit-constitution` and `roadmap-write` skills and show the call from
  the step's `steps[].skill_call` (as in
  [Showing what the user runs](../SKILL.md#showing-what-the-user-runs)); never write or edit a call
  yourself. Do not write either file yourself. If `skill_call` is `null`, `project-context.toml` is
  not valid yet: tell the user to fix it first.
- The constitution's call already tells the skill to cover every section that
  [Constitution](../../../../docs/bootstrap.md#constitution) lists by name. That list is for the
  skill, not homework for the user: say so, and say the user does not need answers for these topics
  now, because the skill asks about them or drafts them. After the block, say the user can add their
  own decisions at the end of the call before sending it.
- Do not ask the user whether to remove the Sync Impact Report comment at the top of the
  constitution, and if `speckit-constitution` asks, tell them it can stay: the `pull_request` step
  removes it, as [Constitution](../../../../docs/bootstrap.md#constitution) explains.
- People stall on these two because they feel final. Say it plainly, in bold, before the list and
  the skill call. For the constitution: **It doesn't have to be final. A first version is enough,
  the constitution is versioned, and you can amend it later.** For the roadmap: **It isn't final
  either. One entry is enough, and `roadmap-write` can change it at any time, including after the
  bootstrap.** If the user is unsure or has not thought about it much, tell them to send the call as
  it is: the skill drafts a first version from what it already has, and they then accept or edit it;
  their yes on the shown text is what makes it their decision. Do not ask for draft wording in the
  file: a file the skill writes that describes itself as a draft (for example "a draft for the
  project owner to accept or amend") is wrong, and a fix goes through the skill. Also say they can
  stop here and come back later: the progress is kept, and asking to continue the bootstrap in a new
  session picks up at this step.
- Before the approval question, summarize in your own message what the draft decides: its scope, the
  approval count, the sections by name and anything the skill inferred.
- End the constitution step with a yes/no question, never "do you want changes or shall we move on":
  **Do you approve this version of the constitution? Answer yes to continue.** Include an offer to
  show the file (or its path) in the same message, and use your agent's structured-question tool for
  the question when it has one. Their yes is what makes the text theirs.
- A constitution amended before the bootstrap pull request is committed keeps version 1.0.0, because
  no earlier version was ever committed: if `speckit-constitution` proposes a bump, tell it to keep
  1.0.0.

## The `project_context` step

Collect `--required-approvals` and either `--project-number` or `--create-board`
from the user (and `--owner` or `--name` when asked), as described in
[The `project_context` step and the init flags](../../../../docs/bootstrap.md#the-project_context-step-and-the-init-flags).
Pass the same flags to the preview run and to the confirming run; a changed flag gives exit 4. Quote
each value for the shell: wrap each value in single quotes and replace each `'` inside it with
`'\''` (the same result as Python's shlex.quote). Show the full command before running it.

## Other decisions

- A `github_settings` title containing "to decide" is the user's decision about the approval count
  (lower the ruleset or raise `required_approvals`): present both options and let the user choose;
  acting on the choice (`--apply --allow-weaken`, or changing `required_approvals`) is the user's.
  When the step is performable, go on with its preview for the other changes.
- When the `bootstrap_issue` step is next and `details.candidates` lists more than one issue, show
  the list (number, title, branch) and ask which one to use. Pass the choice as `--issue N` to the
  confirming run; each candidate has its own `confirm:` line. See
  [Bootstrap issue](../../../../docs/bootstrap.md#bootstrap-issue).
