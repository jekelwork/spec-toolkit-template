"""Reference and rules test for the `project-brief` skill (.agents/skills/project-brief/SKILL.md).

The skill is prose that an agent follows, so this test checks:

- what it names exists: every relative link resolves from the skill's directory, with its anchor;
- what it must say (`SKILL_RULES`, by rule): each rule of
  specs/010-project-interview-in-bootstrap/contracts/project-brief-skill.md has required phrases.

The guard tests remove each required phrase from a copy of the skill and assert that the check
reports that rule.
"""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))

from skill_text_helpers import check_links, remove_phrase, squash  # noqa: E402

SKILL = ROOT / ".agents" / "skills" / "project-brief" / "SKILL.md"
LEAKED_TOKEN = ROOT / ".agents" / "skills" / "bootstrap-guide" / "references" / "leaked-token.md"

# What the skill must state: rule -> phrases (case-sensitive, whitespace-insensitive).
SKILL_RULES = {
    "frontmatter": ("name: project-brief", "project brief"),
    "questions-in-order": (
        "1. What problem does it solve, and for whom?",
        "2. What should the first usable version do?",
        "3. What is out of scope for now?",
        "4. How will you know it works?",
        "5. Which language and framework?",
        "6. Where will it run?",
        "7. How strict should testing be?",
    ),
    "suggestions-for-questions": (
        "two guesses from the project name",
        "online, with a test copy to try changes first",
        "on users' phones",
        "tests for every change",
        "tests for the core logic",
        "light testing for now",
    ),
    "one-question-per-message": ("Ask one question per message", "in the order below"),
    "four-choices": (
        "exactly two suggestions",
        "**propose something for me**",
        "**not sure yet**",
        "four choices",
    ),
    "own-words": ("accept the user's own words",),
    "question-tool": ("structured-question tool", "use it"),
    "follow-up": (
        "at most one follow-up",
        "only when the answer is too vague",
        "with two suggestions",
        "propose an answer yourself and mark it as an assumption",
    ),
    "purpose-line": (
        "The brief says what you build and why; the constitution, how you work; "
        "the roadmap, in what order.",
    ),
    "show-whole-brief": (
        "in its own message",
        "the whole brief",
        "**Do you approve this brief? Answer yes to write it.**",
    ),
    "write-after-yes": (
        "Write `project-brief.md` only after an explicit yes",
        "A change request is not a yes",
        "revise the brief and show it again",
    ),
    "template": (
        "# <project name>",
        "<One sentence: what is built, for whom, and why.>",
        "## Problem and users",
        "## First usable version",
        "## Out of scope for now",
        "## How we know it works",
        "## Starting choices",
        "- Language and framework: …",
        "- Where it runs: …",
        "- Testing: …",
        "## Assumptions",
        "- <Item>: <the proposal> (proposed by the agent).",
        "## Open questions",
        "- <The question, in plain words.>",
        "in this order",
    ),
    "empty-sections": ("`- None.`", "Assumptions and Open questions are always present"),
    "marking": (
        "Mark per answer",
        "stays in its place",
        "its own line under Assumptions",
        "`Not decided yet.`",
        "a whole section or one Starting choices line",
        "the question goes under Open questions",
        "Do not mark answers the user gave or picked",
    ),
    "title": (
        "the project name from `project-context.toml`",
        "the name of the repository directory",
    ),
    "revising": (
        "If `project-brief.md` already exists",
        "show the changed brief",
        "only after a yes",
        "say the brief exists and ask what to change",
    ),
    "bootstrap-review": (
        "In the bootstrap review",
        "a fix that does not change what the brief decides is made without asking",
        "a fix that changes an answer is the adopter's choice in the review's one question",
    ),
    "no-other-file": ("Write no other file",),
    "next-step": ("After writing a new brief, say the next step is the constitution",),
    "stopped-midway": (
        "If the user stops before the yes, write nothing",
        "start again from question 1",
    ),
    "leaked-token": (
        "A token, key or 40-character hexadecimal string in an answer",
        "stop, do not repeat it",
        "[leaked-token rules](../bootstrap-guide/references/leaked-token.md)",
    ),
    "neutral": ("Name no one and no repository except the project name",),
}

# Words that name an adopter, a maintainer or this repository; the skill must not contain them.
FORBIDDEN = ("jekel", "jerkel", "spec-toolkit", "vba-agentic", "ROADMAP.md", "issue #")


def check_skill_rules(text):
    flat = squash(text)
    return [f"rule {rule!r} lacks {needle!r}"
            for rule, needles in SKILL_RULES.items()
            for needle in needles if squash(needle) not in flat]


class ProjectBriefSkillTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = SKILL.read_text(encoding="utf-8")

    def test_skill_exists_with_frontmatter(self):
        self.assertTrue(self.text.startswith("---\nname: project-brief\ndescription: "))

    def test_rules(self):
        self.assertEqual(check_skill_rules(self.text), [])

    def test_links_resolve(self):
        self.assertEqual(check_links(self.text, SKILL), [])

    def test_leaked_token_link_resolves_to_the_guide_reference(self):
        self.assertTrue(LEAKED_TOKEN.is_file())
        self.assertEqual((SKILL.parent / "../bootstrap-guide/references/leaked-token.md").resolve(),
                         LEAKED_TOKEN.resolve())

    def test_names_no_adopter_maintainer_or_repository(self):
        lowered = self.text.lower()
        self.assertEqual([w for w in FORBIDDEN if w.lower() in lowered], [])

    def test_is_compact(self):
        self.assertLess(len(self.text.splitlines()), 130)

    def test_template_headings_in_order(self):
        positions = [self.text.index(h) for h in (
            "## Problem and users", "## First usable version", "## Out of scope for now",
            "## How we know it works", "## Starting choices", "## Assumptions",
            "## Open questions")]
        self.assertEqual(positions, sorted(positions))


class GuardTests(unittest.TestCase):
    """Removing any required phrase must make the check report that rule."""

    @classmethod
    def setUpClass(cls):
        cls.text = SKILL.read_text(encoding="utf-8")

    def test_every_phrase_is_guarded(self):
        for rule, needles in SKILL_RULES.items():
            for needle in needles:
                with self.subTest(rule=rule, needle=needle):
                    broken = remove_phrase(self.text, needle)
                    self.assertIn(f"rule {rule!r} lacks {needle!r}", check_skill_rules(broken))

    def test_broken_link_is_reported(self):
        broken = self.text.replace("references/leaked-token.md", "references/missing.md")
        self.assertTrue(check_links(broken, SKILL))


if __name__ == "__main__":
    unittest.main()
