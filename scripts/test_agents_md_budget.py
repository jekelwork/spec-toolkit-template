"""Budget and layout test for AGENTS.md.

The toolkit part runs from the `## Toolkit rules` heading to the end of the file. Its rules, up to
the `## Where to find what` heading (an index table of pointers, which is not counted), hold at most
800 words (whitespace-separated, HTML comments excluded). Everything between the title and that
heading is the adopter's "Project rules": the toolkit never reads it, so subsections an adopter adds
there do not count. The first `##` heading after the title is `## Project rules`.
"""

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
AGENTS = ROOT / "AGENTS.md"
BUDGET = 800
PROJECT_HEADING = "## Project rules"
TOOLKIT_HEADING = "## Toolkit rules"
INDEX_HEADING = "## Where to find what"
COMMENT = re.compile(r"<!--.*?-->", re.S)


def heading_lines(text, heading):
    return [m for m in re.finditer(rf"^{re.escape(heading)}[ \t]*$", text, re.M)]


def toolkit_part(text):
    """The text from the `## Toolkit rules` heading to the end of the file, or None."""
    found = heading_lines(text, TOOLKIT_HEADING)
    return text[found[0].start():] if len(found) == 1 else None


def counted_part(text):
    """The toolkit part up to the `## Where to find what` heading, or None without the part."""
    part = toolkit_part(text)
    if part is None:
        return None
    index = heading_lines(part, INDEX_HEADING)
    return part[:index[0].start()] if index else part


def word_count(text):
    return len(COMMENT.sub("", text).split())


def layout_errors(text):
    errors = []
    headings = [m.group(0).strip() for m in re.finditer(r"^## .*$", COMMENT.sub("", text), re.M)]
    if not headings or headings[0] != PROJECT_HEADING:
        errors.append(f"the first `##` heading after the title must be `{PROJECT_HEADING}`")
    if len(heading_lines(text, PROJECT_HEADING)) != 1:
        errors.append(f"`{PROJECT_HEADING}` must appear exactly once")
    if len(heading_lines(text, TOOLKIT_HEADING)) != 1:
        errors.append(f"`{TOOLKIT_HEADING}` must appear exactly once")
    else:
        part = counted_part(text)
        if word_count(part) > BUDGET:
            errors.append(f"the toolkit part has {word_count(part)} words; the limit is {BUDGET}")
    return errors


def fixture(project="", toolkit_words=10):
    body = " ".join(["word"] * toolkit_words)
    return (f"# Agent Instructions\n\n{PROJECT_HEADING}\n\n<!-- mine -->\n{project}\n"
            f"{TOOLKIT_HEADING}\n\n{body}\n")


class AgentsMdBudgetTest(unittest.TestCase):
    def setUp(self):
        self.text = AGENTS.read_text(encoding="utf-8")

    def test_the_real_file_is_within_budget_and_laid_out(self):
        self.assertEqual([], layout_errors(self.text))

    def test_a_file_within_budget_passes(self):
        self.assertEqual([], layout_errors(fixture(toolkit_words=BUDGET - 10)))

    def test_a_toolkit_part_over_budget_fails(self):
        self.assertTrue(layout_errors(fixture(toolkit_words=BUDGET + 20)))

    def test_the_budget_counts_the_heading_itself(self):
        # "## Toolkit rules" is 3 words; the body of BUDGET - 2 makes BUDGET + 1
        self.assertTrue(layout_errors(fixture(toolkit_words=BUDGET - 2)))
        self.assertEqual([], layout_errors(fixture(toolkit_words=BUDGET - 3)))

    def test_html_comments_do_not_count(self):
        text = fixture(toolkit_words=BUDGET - 10) + "<!-- " + "extra " * 500 + "-->\n"
        self.assertEqual([], layout_errors(text))

    def test_adopter_subsections_above_the_toolkit_heading_do_not_count(self):
        project = "\n### Our rules\n\n" + "rule " * 3000 + "\n\n## Another section\n\n" + "more " * 500
        # an adopter's own `##` heading after "Project rules" is theirs; the budget ignores it
        self.assertEqual([], layout_errors(fixture(project=project, toolkit_words=100)))

    def test_a_long_table_after_the_where_to_find_what_heading_does_not_count(self):
        table = "\n".join(f"| question {n} | where to look {n} |" for n in range(400))
        text = fixture(toolkit_words=BUDGET - 10) + f"\n{INDEX_HEADING}\n\n{table}\n"
        self.assertEqual([], layout_errors(text))

    def test_words_before_the_where_to_find_what_heading_still_count(self):
        text = fixture(toolkit_words=BUDGET + 20) + f"\n{INDEX_HEADING}\n\n| a | b |\n"
        self.assertTrue(layout_errors(text))

    def test_the_toolkit_part_starts_at_its_heading(self):
        part = toolkit_part(fixture(project="outside " * 50, toolkit_words=5))
        self.assertTrue(part.startswith(TOOLKIT_HEADING))
        self.assertNotIn("outside", part)

    def test_project_rules_must_come_first(self):
        text = f"# Agent Instructions\n\n## Overview\n\nx\n\n{PROJECT_HEADING}\n\n{TOOLKIT_HEADING}\n\nx\n"
        self.assertTrue(any("first" in e for e in layout_errors(text)))

    def test_a_missing_project_heading_fails(self):
        text = f"# Agent Instructions\n\n{TOOLKIT_HEADING}\n\nx\n"
        self.assertTrue(layout_errors(text))

    def test_a_missing_toolkit_heading_fails(self):
        text = f"# Agent Instructions\n\n{PROJECT_HEADING}\n\nx\n"
        self.assertTrue(any("exactly once" in e for e in layout_errors(text)))

    def test_a_duplicated_toolkit_heading_fails(self):
        text = fixture() + f"\n{TOOLKIT_HEADING}\n\nmore\n"
        self.assertTrue(any("exactly once" in e for e in layout_errors(text)))


if __name__ == "__main__":
    unittest.main()
