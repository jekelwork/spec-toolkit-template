# Agent Instructions

## Project rules

<!-- Your project's own rules. The toolkit's tests, checks and updates never read or change this section. -->

## Toolkit rules

The constitution (`.specify/memory/constitution.md`) wins over everything here and over `project-context.toml` (the project name) and `project-brief.md` (when present, what is built and why). [docs/rule-map.md](docs/rule-map.md) maps each rule to its enforcer. Follow `start-work` (`.agents/skills/start-work/SKILL.md`) before a branch or issue, `open-pull-request` (`.agents/skills/open-pull-request/SKILL.md`) before a pull request.

- **Ask the user before every commit and push.** Never commit (amend and squash too) or push without approval; ask for both together, with summary and message. Sub-agents never commit, push or open pull requests. Between tasks: see `start-work`.
- **Prefer the `gh` CLI over a GitHub MCP.**
- **Run Spec Kit steps only through the `speckit-*` skills, and run their hooks.** Never hand-edit Spec Kit artifacts (`tasks.md` excepted). Before each step re-read `.specify/extensions.yml` and run every enabled `before_<step>` and `after_<step>` hook, in order. Mandatory hooks run without asking and are never skipped, reordered or substituted; ask about optional ones. If a hook fails, stop and show it; never edit `extensions.yml` to get past it. End each step with `Hooks run: <hook>: <ran|skipped|failed>, ...`.
- **Follow the step order: specify, clarify, plan, tasks, analyze, implement.** Skip clarify only when the user says the work is a spike (the `clarify-record` skill records it). After clarify, stop for the user to approve the spec. Propose the next step after each one, not a commit (see `start-work` after analyze).
- **Spec and plan merge before tasks.** The `plan-merged.check` hook enforces it; if it fails, stop and tell the user. Never add the `combined-spec-pr-approved` label; `prerequisites-acknowledged` is human-only: agents and automation never apply it, even when asked.
- **Write each required test task before its implementation task.** When the constitution or spec requires automated tests (overriding the `speckit-tasks` default), every behavior change gets one; `check_tasks_order.py` checks the order.
- **Implement only after approval.** Resolve CRITICAL analyze findings, verify the spec-and-plan pull request merged and get the user's approval, as `start-work` describes.
- **Check roadmap dependencies before implementing or resuming.** Use the [roadmap-dependency-check skill](.agents/skills/roadmap-dependency-check/SKILL.md) before implementing, creating a Phase branch, moving a Phase issue to In Progress or launching agents; stop on blockers unless the user explicitly acknowledges the exact blockers. If the skill or hooks are unavailable, stop and fix that first.
- **Suggest a roadmap entry for cross-cutting work.** Work spanning several Phases, changing a shared contract or needing its own spec should become a roadmap entry (via `roadmap-write`), not a typed issue; the user decides.
- **Never go beyond the requested task or phase.** Never invent a task ID.
- **Delegate by trigger, one writer per file.** Use the sub-agent whose [trigger](docs/sub-agents.md) applies; the caller owns `tasks.md`. `code-reviewer` reviews each task's diff, `security-auditor` security-sensitive changes and the first deployment.
- **Never edit generated files by hand.** Skills live only in `.agents/skills/`, sub-agents in `agent-definitions/`; `.github/agents/`, `.claude/agents/`, `.codex/agents/` are generated; never copy either elsewhere or recreate `.github/skills/`. Change Spec Kit files only with `scripts/specify.sh`, in their own pull request.
- **Relay every review finding to the user.** Fix Critical and Required findings (Critical and High from other agents), passing fixes to `tdd-implementer` when possible; explain any you think wrong instead. Show other findings with file:line; never fix or dismiss them silently. Exceptions: [Delegated review fixes](docs/review-and-approvals.md#delegated-review-fixes), the bootstrap pull request (`bootstrap-guide`).
- **Keep findings that bear on security out of issues and pull requests.** Findings from `code-reviewer` or `security-auditor` stay out of bodies, comments, review comments and the Open decisions comment until their fix is merged on `main`; they go to the user. When unsure, treat it as one. On a public repository these are public. A security finding the maintainer rejects despite the Merge Gates is recorded only as rejected. A non-public security problem gets no public typed issue and no `## Plan` section: stop and ask the user.
- **GitHub is the worklog.** The issue holds the goal, the pull request body the decisions; no worklog file. Keep pending user decisions in one "Open decisions" comment, written with `scripts/open_decisions.py` ([format](docs/review-and-approvals.md#keeping-the-open-decisions-comment)).
- **After a context reset, run `python3 scripts/work_status.py` first.** Then read the issue and pull request bodies it names. Reconcile new instructions with work under way; recheck roadmap dependencies before resuming.
- **Check the impact of renames, semantic changes and governance text.** Also for authentication, authorization and path checks: search for affected names and consumers, update references, and check new governance text for contradictions before committing. Details: `open-pull-request`.

## Where to find what

| Question | Where to look |
| --- | --- |
| Bootstrap, progress | [docs/bootstrap.md](docs/bootstrap.md); `python3 scripts/bootstrap.py check` |
| Project name | `python3 scripts/project_context.py` |
| Roadmap, progress | [docs/roadmap-format.md](docs/roadmap-format.md); `python3 scripts/roadmap_status.py` |
| Branches, pull requests | [docs/ci-and-conventions.md](docs/ci-and-conventions.md) |
| Reviews, approvals | [docs/review-and-approvals.md](docs/review-and-approvals.md) |
| Sub-agents, skills | [docs/sub-agents.md](docs/sub-agents.md); `python3 scripts/agent_setup.py sync` |
