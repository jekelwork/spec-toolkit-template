"""Tests for work_status.py (019 FR-025, contract resume-and-open-decisions-cli.md)."""

import contextlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))

import blast_radius  # noqa: E402
from fake_github import FakeGitHub  # noqa: E402
import open_decisions  # noqa: E402
import roadmap_issues  # noqa: E402
import start_work  # noqa: E402
import work_status  # noqa: E402

TASKS = """# Tasks

- [x] T001 done thing
- [ ] T002 first open
  continuation line
* [ ] T003 second open
- [ ] T01 not a task
"""
BRANCH = "7-phase-1-kickoff"


def git(root, *args):
    result = subprocess.run(["git", "-C", str(root), *args], capture_output=True,
                            encoding="utf-8", check=False)
    if result.returncode != 0:
        raise AssertionError(result.stderr)
    return result.stdout


def run_main(*argv, root):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = work_status.main(list(argv), root=root)
    return code, out.getvalue(), err.getvalue()


class WorkStatusTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name) / "proj"
        git(Path(directory.name), "init", "-q", "-b", "main", str(self.root))
        git(self.root, "config", "user.email", "t@example.com")
        git(self.root, "config", "user.name", "t")
        git(self.root, "config", "commit.gpgsign", "false")
        feature = self.root / "specs" / "900-thing"
        feature.mkdir(parents=True)
        (feature / "tasks.md").write_text(TASKS, encoding="utf-8")
        git(self.root, "add", "-A")
        git(self.root, "commit", "-q", "-m", "first")
        git(self.root, "checkout", "-q", "-b", BRANCH)

        self.fake = FakeGitHub()
        marker = roadmap_issues.phase_marker("specs/900-thing", "phase-1")
        self.fake.add_issue(7, f"{marker}\n\nBody", title="Phase 1: Kickoff", label="Story")
        self.origin_repo = ("o", "r")
        for patcher in (
            patch.object(blast_radius, "gh", self.fake),
            patch.object(start_work, "origin_url",
                         side_effect=lambda root: "https://github.com/o/r.git"),
            patch.object(start_work.bootstrap, "remote_defaults",
                         side_effect=lambda root, run: self.origin_repo),
        ):
            patcher.start()
        self.addCleanup(patch.stopall)

    def data(self):
        code, out, err = run_main("--json", root=self.root)
        self.assertEqual(0, code, err)
        return json.loads(out)

    def test_phase_branch_shows_everything(self):
        self.fake.add_pull_request(20, "Phase 1", head_ref=BRANCH)
        self.fake.pull_requests[20]["head"]["sha"] = "abc"
        self.fake.check_runs["abc"] = [
            {"name": "a", "status": "completed", "conclusion": "success"},
            {"name": "b", "status": "in_progress", "conclusion": None}]
        self.fake.add_comment(7, f"{open_decisions.MARKER}\n- Item: open", login="tester")
        (self.root / "new.txt").write_text("x", encoding="utf-8")
        data = self.data()
        self.assertEqual(BRANCH, data["branch"])
        self.assertEqual({"number": 7, "title": "Phase 1: Kickoff", "state": "open"}, data["issue"])
        self.assertEqual({"number": 20, "checks": "pending"}, data["pull_request"])
        self.assertEqual(["- Item: open"], data["open_decisions"])
        self.assertEqual(["?? new.txt"], data["git_status"])
        self.assertEqual("specs/900-thing", data["tasks"]["feature"])
        self.assertEqual(["- [ ] T002 first open", "* [ ] T003 second open"],
                         data["tasks"]["unchecked"])

    def test_checks_states(self):
        self.fake.add_pull_request(20, "P", head_ref=BRANCH)
        self.fake.pull_requests[20]["head"]["sha"] = "abc"
        for runs, expected in (
            ([], "none"),
            ([{"name": "a", "status": "completed", "conclusion": "success"}], "passing"),
            ([{"name": "a", "status": "completed", "conclusion": "failure"}], "failing"),
        ):
            with self.subTest(expected=expected):
                self.fake.check_runs["abc"] = runs
                self.assertEqual(expected, self.data()["pull_request"]["checks"])

    def test_missing_parts_print_none(self):
        git(self.root, "checkout", "-q", "main")
        code, out, _ = run_main(root=self.root)
        self.assertEqual(0, code)
        self.assertIn("Branch: main", out)
        for label in ("Issue: none", "Pull request: none", "Open decisions: none",
                      "Git status: none", "Tasks: none"):
            self.assertIn(label, out)

    def test_text_output_has_each_part(self):
        self.fake.add_comment(7, f"{open_decisions.MARKER}\n- Item: open", login="tester")
        code, out, _ = run_main(root=self.root)
        self.assertEqual(0, code)
        self.assertIn(f"Branch: {BRANCH}", out)
        self.assertIn("Issue: #7", out)
        self.assertIn("> - Item: open", out)
        self.assertIn("T002 first open", out)
        self.assertNotIn("T001", out)

    def test_it_changes_nothing(self):
        self.fake.add_pull_request(20, "P", head_ref=BRANCH)
        self.fake.pull_requests[20]["head"]["sha"] = "abc"
        self.fake.add_comment(7, f"{open_decisions.MARKER}\n- Item", login="tester")
        before = git(self.root, "status", "--porcelain")
        run_main(root=self.root)
        run_main("--json", root=self.root)
        self.assertEqual([], self.fake.mutations())
        self.assertEqual(before, git(self.root, "status", "--porcelain"))

    def test_comment_text_only_from_the_gh_user(self):
        self.fake.add_comment(7, f"{open_decisions.MARKER}\n- Other", author_association="OWNER",
                              login="x")
        self.assertIsNone(self.data()["open_decisions"])

    def test_comment_text_is_escaped(self):
        self.fake.add_comment(7, f"{open_decisions.MARKER}\n- \x1b[31mred", login="tester")
        _, out, _ = run_main(root=self.root)
        self.assertNotIn("\x1b", out)

    def test_two_marked_comments_are_reported_not_hidden(self):
        self.fake.add_comment(7, f"{open_decisions.MARKER}\n- A", login="tester")
        self.fake.add_comment(7, f"{open_decisions.MARKER}\n- B", login="tester")
        code, out, _ = run_main(root=self.root)
        self.assertEqual(0, code)
        self.assertIn("7001", out)
        self.assertIn("7002", out)
        self.assertNotIn("- A", out)

    def test_issue_of_an_outsider_gives_no_task_list(self):
        self.fake.issues[7]["author_association"] = "NONE"
        self.assertIsNone(self.data()["tasks"])

    def test_origin_that_differs_from_gh_exits_1(self):
        self.origin_repo = ("other", "repo")
        code, _, err = run_main(root=self.root)
        self.assertEqual(1, code)

    def test_github_failure_exits_2(self):
        self.fake.fail_on = lambda args: args[0] == "api"
        code, _, err = run_main(root=self.root)
        self.assertEqual(2, code)
        self.assertIn("Error", err)

    def test_branch_in_the_pulls_query_is_url_encoded(self):
        run_main(root=self.root)
        pulls = [c for c in self.fake.calls if any("/pulls?" in a for a in c)]
        self.assertIn(f"head=o%3A{BRANCH}", " ".join(pulls[0]))

    def test_garbled_github_answers_exit_2(self):
        real = self.fake
        for fragment in ("/pulls?", "/check-runs?"):
            with self.subTest(fragment=fragment):
                self.fake.add_pull_request(20, "P", head_ref=BRANCH)
                self.fake.pull_requests[20]["head"]["sha"] = "abc"

                def garbled(*args, check=True, fragment=fragment):
                    if any(fragment in a for a in args):
                        return SimpleNamespace(returncode=0, stdout="not json\n", stderr="")
                    return real(*args, check=check)

                with patch.object(blast_radius, "gh", garbled):
                    code, _, err = run_main(root=self.root)
                self.assertEqual(2, code)
                self.assertIn("Error", err)

    def test_git_failure_exits_2(self):
        code, _, err = run_main(root=self.root / "nowhere")
        self.assertEqual(2, code)


if __name__ == "__main__":
    unittest.main()
