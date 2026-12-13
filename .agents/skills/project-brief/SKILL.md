---
name: project-brief
description: Ask the short project questions and write project-brief.md, the project brief. Use it when the bootstrap's project_brief step calls it, or when the user asks for a project brief or a change to it.
---

# Write the project brief

Ask seven short questions, then write `project-brief.md` at the repository root. Keep your wording
plain and short. Name no one and no repository except the project name.

## When it runs

- The bootstrap's `project_brief` step calls it, or the user asks for a project brief.
- If `project-brief.md` already exists and the user asks for a change, show the changed brief and
  write it only after a yes. If they ask to start over, say the brief exists and ask what to change.
- The title is the project name from `project-context.toml`, or the name of the repository directory
  when that file does not exist.

## The questions

Ask one question per message, in the order below:

1. What problem does it solve, and for whom? Suggest two guesses from the project name.
2. What should the first usable version do? Suggest two that fit answer 1.
3. What is out of scope for now? Suggest two that fit answers 1 and 2.
4. How will you know it works? Suggest two measurable signals.
5. Which language and framework? Suggest two common fits for the product.
6. Where will it run? Suggest two plain places, for example "online, with a test copy to try changes
   first" and "on users' phones".
7. How strict should testing be? Suggest two of: tests for every change; tests for the core logic;
   light testing for now.

Every question has exactly two suggestions plus **propose something for me** and **not sure yet**:
four choices in all. Also accept the user's own words. If your coding agent has a
structured-question tool, use it.

**Follow-up.** Ask at most one follow-up per question, only when the answer is too vague to write
its section (for example "todo app" for question 1), with two suggestions. If it is still vague,
propose an answer yourself and mark it as an assumption.

## Show the brief, then write it

1. Show, in its own message, the line "The brief says what you build and why; the constitution, how
   you work; the roadmap, in what order.", then the whole brief, then ask **Do you approve this
   brief? Answer yes to write it.**
2. Write `project-brief.md` only after an explicit yes to the text you showed. A change request is
   not a yes: revise the brief and show it again.
3. Write no other file. After writing a new brief, say the next step is the constitution.
4. If the user stops before the yes, write nothing. When they ask again, start again from
   question 1.

In the bootstrap review, the review's rules stand in for the yes: a fix that does not change what
the brief decides is made without asking; a fix that changes an answer is the adopter's choice in
the review's one question.

## The brief

````markdown
# <project name>

<One sentence: what is built, for whom, and why.>

## Problem and users

## First usable version

## Out of scope for now

## How we know it works

## Starting choices

- Language and framework: …
- Where it runs: …
- Testing: …

## Assumptions

- <Item>: <the proposal> (proposed by the agent).

## Open questions

- <The question, in plain words.>
````

- Use the headings exactly as above, in this order. Assumptions and Open questions are always
  present; an empty one holds `- None.`
- A section holds the user's answer in their words. Do not mark answers the user gave or picked.
- Mark per answer. An answer you filled in ("propose something for me", or after a vague answer)
  stays in its place and gets its own line under Assumptions naming the item and the proposal.
- A "not sure yet" answer's place holds `Not decided yet.` and the question goes under Open
  questions. This works for a whole section or one Starting choices line.

## If a secret shows up

A token, key or 40-character hexadecimal string in an answer: stop, do not repeat it, and follow the
[leaked-token rules](../bootstrap-guide/references/leaked-token.md).
