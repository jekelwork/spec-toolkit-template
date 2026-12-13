"""Tests for open_decisions.py (019 FR-025a, contract resume-and-open-decisions-cli.md)."""

import contextlib
import io
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))

import blast_radius  # noqa: E402
from fake_github import FakeGitHub  # noqa: E402
import open_decisions  # noqa: E402
import start_work  # noqa: E402

MARKER = open_decisions.MARKER


def run_main(*argv, root):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = open_decisions.main(list(argv), root=root)
    return code, out.getvalue(), err.getvalue()


class OpenDecisionsTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.dir = Path(directory.name)
        self.root = self.dir / "proj"
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        self.fake = FakeGitHub()
        self.fake.add_issue(5, "body", title="CHORE: tidy")
        self.origin_repo = ("o", "r")
        self.origin_url = "https://github.com/o/r.git"
        for patcher in (
            patch.object(blast_radius, "gh", self.fake),
            patch.object(start_work, "origin_url", side_effect=lambda root: self.origin_url),
            patch.object(start_work.bootstrap, "remote_defaults",
                         side_effect=lambda root, run: self.origin_repo),
        ):
            patcher.start()
        self.addCleanup(patch.stopall)

    def items(self, text):
        path = self.dir / "items.md"
        path.write_text(text, encoding="utf-8")
        return str(path)

    def set(self, text):
        return run_main("set", "5", "--file", self.items(text), root=self.root)

    def bodies(self):
        return [c["body"] if isinstance(c, dict) else c
                for c in self.fake.comments[5] if c is not None]

    def test_set_creates_one_marked_comment(self):
        code, out, _ = self.set("- Name: open, why\n")
        self.assertEqual(0, code)
        self.assertEqual(1, len(self.bodies()))
        self.assertIn(MARKER, self.bodies()[0])
        self.assertIn("- Name: open, why", self.bodies()[0])

    def test_second_set_edits_in_place(self):
        self.set("- A: open\n")
        code, _, _ = self.set("- A: decided\n")
        self.assertEqual(0, code)
        self.assertEqual(1, len(self.bodies()))
        self.assertIn("- A: decided", self.bodies()[0])
        self.assertNotIn("- A: open", self.bodies()[0])
        posts = [c for c in self.fake.calls if "POST" in c]
        self.assertEqual(1, len(posts))

    def test_empty_file_deletes_the_comment(self):
        self.set("- A: open\n")
        code, out, _ = self.set("\n  \n")
        self.assertEqual(0, code)
        self.assertEqual([], self.bodies())

    def test_empty_file_with_no_comment_changes_nothing(self):
        code, out, _ = self.set("")
        self.assertEqual(0, code)
        self.assertEqual([], self.fake.mutations())

    def test_show_prints_items_as_quoted_data_without_the_marker(self):
        self.set("- A: open\n- B: decided\n")
        code, out, _ = run_main("show", "5", root=self.root)
        self.assertEqual(0, code)
        self.assertIn("> - A: open", out)
        self.assertIn("> - B: decided", out)
        self.assertNotIn(MARKER, out)

    def test_show_with_no_comment_says_none(self):
        code, out, _ = run_main("show", "5", root=self.root)
        self.assertEqual(0, code)
        self.assertEqual("none\n", out)

    def test_show_escapes_control_characters(self):
        self.fake.add_comment(5, f"{MARKER}\n- \x1b[31mred", login="tester")
        _, out, _ = run_main("show", "5", root=self.root)
        self.assertNotIn("\x1b", out)
        self.assertIn("\\x1b", out)

    def test_two_marked_comments_refuse_naming_both(self):
        self.fake.add_comment(5, f"{MARKER}\n- A", login="tester")
        self.fake.add_comment(5, f"{MARKER}\n- B", login="tester")
        for argv in (["show", "5"], ["set", "5", "--file", self.items("- C\n")]):
            with self.subTest(argv=argv):
                before = len(self.fake.mutations())
                code, _, err = run_main(*argv, root=self.root)
                self.assertEqual(1, code)
                self.assertIn("5001", err)
                self.assertIn("5002", err)
                self.assertEqual(before, len(self.fake.mutations()))

    def test_marked_comment_of_another_user_is_ignored_even_a_trusted_one(self):
        self.fake.add_comment(5, f"{MARKER}\n- theirs", author_association="OWNER", login="x")
        self.fake.add_comment(5, f"{MARKER}\n- theirs too", author_association="NONE", login="y")
        code, out, _ = run_main("show", "5", root=self.root)
        self.assertEqual("none\n", out)
        self.set("- mine\n")
        self.assertEqual(3, len(self.bodies()))
        self.assertIn("- theirs", self.bodies()[0])
        self.assertIn("- mine", self.bodies()[2])

    def test_comment_that_does_not_start_with_the_marker_is_ignored(self):
        self.fake.add_comment(5, f"Note\n{MARKER}\n- mine", login="tester")
        _, out, _ = run_main("show", "5", root=self.root)
        self.assertEqual("none\n", out)

    def test_file_over_64_kb_is_refused(self):
        code, _, err = self.set("x" * (64 * 1024 + 1))
        self.assertEqual(1, code)
        self.assertIn("64 KB", err)
        self.assertEqual([], self.bodies())

    def test_items_with_the_marker_are_refused(self):
        code, _, err = self.set(f"- A {MARKER}\n")
        self.assertEqual(1, code)
        self.assertEqual([], self.bodies())

    def test_missing_file_is_refused(self):
        code, _, err = run_main("set", "5", "--file", str(self.dir / "none.md"), root=self.root)
        self.assertEqual(1, code)
        self.assertIn("none.md", err)

    def test_origin_that_differs_from_gh_is_refused(self):
        self.origin_repo = ("other", "repo")
        code, _, err = self.set("- A\n")
        self.assertEqual(1, code)
        self.assertEqual([], self.fake.mutations())

    def test_github_failure_is_exit_2(self):
        self.fake.fail_on = lambda args: args[0] == "api" and "comments" in " ".join(args)
        code, _, err = run_main("show", "5", root=self.root)
        self.assertEqual(2, code)
        self.assertIn("Error", err)


if __name__ == "__main__":
    unittest.main()
