"""Tests for the pull request template, .github/pull_request_template.md.

The template is published to every project created from the toolkit, so it must name no
repository, owner, issue or person, and it must keep the sections the merge danger rule and
the PR conventions check rely on. The `open-pull-request` skill rule that tells agents to fill it is guarded
here too.
"""

import re
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))
import pr_conventions  # noqa: E402
from skill_text_helpers import squash  # noqa: E402

PR_TEMPLATE = ROOT / ".github" / "pull_request_template.md"
OPEN_PR_SKILL = ROOT / ".agents" / "skills" / "open-pull-request" / "SKILL.md"
PR_TEMPLATE_SECTIONS = ("## Summary", "## Evidence", "## Merge danger", "## Decisions", "## Review")
MERGE_DANGER_RULE_PHRASES = (
    "**Fill the pull request template.**",
    "**Fill the Rule change line when the pull request changes a rule.**",
    "`.github/pull_request_template.md`",
    "The bootstrap pull request is exempt",
    "the door is one-way when the diff touches a path of an irreversible failure",
    "Keep security details out of every Merge danger line",
    "docs/review-and-approvals.md#merge-danger",
)


def pr_template_leaks(text, project_context_path=ROOT / "project-context.toml"):
    """Lists the things in the pull request template that would leak this repository."""
    leaks = []
    if re.search(r"#\d", text):
        leaks.append("an issue number (#<digits>)")
    if re.search(r"(?<![\w.])@\w", text):
        leaks.append("an @ mention")
    if project_context_path.is_file():
        context = tomllib.loads(project_context_path.read_text(encoding="utf-8"))
        for value in (context.get("project", {}).get("name"),
                      context.get("github_project", {}).get("owner")):
            if value and re.search(rf"(?<![\w-]){re.escape(value)}(?![\w-])", text, re.I):
                leaks.append(f"the project-specific name {value!r}")
    return leaks


class PullRequestTemplateTest(unittest.TestCase):
    def setUp(self):
        self.text = PR_TEMPLATE.read_text(encoding="utf-8")

    def test_has_the_sections_in_order(self):
        positions = [self.text.find(f"\n{heading}\n") for heading in PR_TEMPLATE_SECTIONS]
        self.assertNotIn(-1, positions)
        self.assertEqual(sorted(positions), positions)

    def test_names_no_repository_owner_issue_or_person(self):
        self.assertEqual([], pr_template_leaks(self.text))

    def test_the_leak_check_finds_a_planted_name(self):
        context = ROOT / "project-context.toml"
        if not context.is_file():
            self.skipTest("no project-context.toml in an uninitialized template")
        name = tomllib.loads(context.read_text(encoding="utf-8"))["project"]["name"]
        self.assertTrue(pr_template_leaks(self.text + f"\nSee {name}.\n"))
        self.assertTrue(pr_template_leaks(self.text + "\nCloses #12\n"))
        self.assertTrue(pr_template_leaks(self.text + "\nThanks @someone\n"))

    def test_a_short_project_name_inside_a_word_is_no_leak(self):
        with tempfile.TemporaryDirectory() as directory:
            context = Path(directory) / "project-context.toml"
            context.write_text('[project]\nname = "door"\n', encoding="utf-8")
            self.assertEqual([], pr_template_leaks("The doors are open.\n", context))
            self.assertTrue(pr_template_leaks("A door.\n", context))

    def test_the_unfilled_template_fails_the_door_check(self):
        with self.assertRaises(pr_conventions.ConventionError):
            pr_conventions.check_merge_danger_door(self.text, "12-chore-example")

    def test_the_template_has_the_rule_change_line_and_it_fails_unfilled(self):
        self.assertIn(
            "**Rule change:** none | check - <enforcer> | prose - <why no check can enforce it>",
            self.text,
        )
        merge_danger = self.text.split("## Merge danger")[1].split("## Decisions")[0]
        self.assertIn("**Rule change:**", merge_danger)
        with self.assertRaises(pr_conventions.ConventionError):
            pr_conventions.check_rule_change(self.text, "12-chore-example", ["AGENTS.md"])

    def test_the_template_has_no_blast_radius_block_markers(self):
        self.assertNotIn("## Blast radius", self.text)
        self.assertNotIn("<!-- blast-radius:", self.text)

    def test_the_open_pull_request_skill_tells_agents_to_fill_the_template(self):
        flat = squash(OPEN_PR_SKILL.read_text(encoding="utf-8"))
        for phrase in MERGE_DANGER_RULE_PHRASES:
            with self.subTest(phrase=phrase):
                self.assertIn(squash(phrase), flat)


if __name__ == "__main__":
    unittest.main()
