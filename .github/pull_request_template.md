<!-- Link the issue on its own line below this comment: "Closes #" and the issue number for an issue branch, or "Part of #" and the Phase issue number for a Phase branch, so a partial merge does not close the Phase. The PR conventions check adds the line when it is missing. -->

## Summary

<!-- The smallest view that shows the change: a short list, a file tree, a call tree, pseudocode or a shaped diff. No preamble. -->

## Evidence

<!-- Before and after: the test or check that failed and now passes, or the output that changed. "Tests pass" alone is a claim, not evidence. -->

## Merge danger

<!--
Door: a two-way door is cheap to walk back; a one-way door is not (it deletes data, publishes something others copy, writes to a real repository, or changes a contract others depend on). It is one-way when the change touches a path of an irreversible failure in [blast_radius] of project-context.toml, unless you say why that failure is out of reach. Write one-way or two-way, then after a dash how a mistake is undone or why it cannot be. CI fails the pull request until this line is filled in.
Irreversible failures in reach: "none", "none configured" when project-context.toml has no [blast_radius] section, or the names from it.
Rule change: when the pull request changes AGENTS.md, an agent definition, a skill, docs/rule-map.md or a file the rule map names, write none (wording only), check - and the enforcer of the new or changed rule, or prose - and why no check can enforce it. CI fails the pull request until this line is filled in; it passes when no such file changed.
Keep security details out of this section. See docs/review-and-approvals.md#merge-danger.
-->

**Door:** one-way | two-way — <how a mistake is undone, or why it cannot be>

**Blast radius:** <what breaks if this is wrong, and who would notice>

**Irreversible failures in reach:** <none, none configured, or names>

**Rule change:** none | check - <enforcer> | prose - <why no check can enforce it>

## Decisions

<!-- Decided items from the issue's "Open decisions" comment, each with its reason. -->

## Review

<!-- The code-reviewer verdict on the exact final diff and its own door call, and any Critical or Required finding the maintainer rejected, with the reason. No findings that bear on security. -->
