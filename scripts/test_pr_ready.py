"""Tests for pr_ready.py (019 FR-019, contract pr-ready-cli.md).

Each test runs the command in a clone of a bare "origin" repository. The repository checks are
replaced by a stub, because they run the whole test suite.
"""

import contextlib
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))

import pr_ready  # noqa: E402


def git(root, *args):
    result = subprocess.run(
        ["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@example.com",
         "-c", "commit.gpgsign=false", *args],
        capture_output=True, encoding="utf-8", check=False)
    if result.returncode != 0:
        raise AssertionError(f"git {args} failed: {result.stderr}")
    return result.stdout.strip()


def commit(root, name):
    (Path(root) / name).write_text(name, encoding="utf-8")
    git(root, "add", name)
    git(root, "commit", "-q", "-m", name)


class PrReadyTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name).resolve()
        self.origin = self.base / "origin.git"
        git(self.base, "init", "-q", "--bare", "-b", "main", str(self.origin))
        self.other = self.base / "other"
        git(self.base, "clone", "-q", str(self.origin), str(self.other))
        git(self.other, "checkout", "-q", "-b", "main")
        commit(self.other, "first")
        git(self.other, "push", "-q", "origin", "main")
        self.root = self.base / "proj"
        git(self.base, "clone", "-q", str(self.origin), str(self.root))
        git(self.root, "checkout", "-q", "-b", "1-feature")
        commit(self.root, "work")
        git(self.root, "push", "-q", "origin", "1-feature")
        self.checks = (0, "")
        self.check_roots = []  # the folder every stubbed run of the repository checks was given

    def stub_checks(self, root):
        self.check_roots.append(Path(root))
        return self.checks

    def run_command(self, root=None):
        out, err = io.StringIO(), io.StringIO()
        with patch.object(pr_ready, "run_repository_checks", self.stub_checks), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = pr_ready.main([], root=root or self.root)
        return code, out.getvalue(), err.getvalue()

    def lines(self, out):
        return out.strip().splitlines()

    def test_a_ready_branch_passes_with_one_ok_line_per_check(self):
        code, out, _ = self.run_command()
        self.assertEqual(code, 0, out)
        lines = self.lines(out)
        self.assertEqual(len(lines), 4)
        self.assertTrue(all(line.endswith(": ok") for line in lines), out)

    def test_a_branch_behind_main_fails_and_says_how_to_update(self):
        commit(self.other, "newer")
        git(self.other, "push", "-q", "origin", "main")
        code, out, _ = self.run_command()
        self.assertEqual(code, 1)
        self.assertIn("FAIL: ", out)
        self.assertIn("git merge origin/main", out)
        self.assertIn("approval", out)
        self.assertEqual(sum("FAIL" in line for line in self.lines(out)), 1)

    def test_uncommitted_files_fail(self):
        (self.root / "loose.txt").write_text("x", encoding="utf-8")
        code, out, _ = self.run_command()
        self.assertEqual(code, 1)
        self.assertIn("uncommitted", out)

    def test_a_modified_tracked_file_fails(self):
        (self.root / "work").write_text("changed", encoding="utf-8")
        self.assertEqual(self.run_command()[0], 1)

    def test_an_unpushed_head_shows_both_commits(self):
        commit(self.root, "more")
        remote = git(self.root, "ls-remote", "origin", "1-feature").split()[0]
        head = git(self.root, "rev-parse", "HEAD")
        code, out, _ = self.run_command()
        self.assertEqual(code, 1)
        self.assertIn(head, out)
        self.assertIn(remote, out)

    def push_from_other(self, name):
        git(self.other, "fetch", "-q", "origin")
        git(self.other, "checkout", "-q", "-B", "1-feature", "origin/1-feature")
        commit(self.other, name)
        git(self.other, "push", "-q", "origin", "1-feature")

    def test_a_local_branch_behind_the_remote_says_to_pull(self):
        self.push_from_other("theirs")
        code, out, _ = self.run_command()
        self.assertEqual(code, 1)
        self.assertIn("git pull --ff-only", out)
        self.assertNotIn("push it", out)
        self.assertIn(git(self.root, "rev-parse", "HEAD"), out)
        self.assertIn(git(self.root, "ls-remote", "origin", "1-feature").split()[0], out)

    def test_an_unpushed_head_says_to_push(self):
        commit(self.root, "more")
        _, out, _ = self.run_command()
        self.assertIn("push it", out)
        self.assertNotIn("git pull", out)

    def test_a_diverged_branch_says_so(self):
        self.push_from_other("theirs")
        commit(self.root, "mine")
        code, out, _ = self.run_command()
        self.assertEqual(code, 1)
        self.assertIn("diverged", out)
        self.assertIn(git(self.root, "rev-parse", "HEAD"), out)
        self.assertIn(git(self.root, "ls-remote", "origin", "1-feature").split()[0], out)

    def test_main_is_not_a_pull_request_branch(self):
        git(self.root, "checkout", "-q", "main")
        code, out, _ = self.run_command()
        self.assertEqual(code, 1)
        lines = self.lines(out)
        self.assertEqual(len(lines), 1, out)
        self.assertTrue(lines[0].startswith("branch: FAIL: "), out)
        self.assertIn("main", lines[0])
        self.assertEqual(self.check_roots, [], "no check runs on main")

    def test_a_detached_head_fails_the_pushed_check(self):
        git(self.root, "checkout", "-q", "--detach")
        code, out, _ = self.run_command()
        self.assertEqual(code, 1)
        self.assertIn("not on a branch", out)

    def test_the_root_defaults_to_the_repository_top_folder_from_any_folder_in_it(self):
        sub = self.root / "docs" / "deep"
        sub.mkdir(parents=True)
        old = os.getcwd()
        self.addCleanup(os.chdir, old)
        for name, folder in (("top folder", self.root), ("subfolder", sub)):
            with self.subTest(name):
                self.check_roots.clear()
                os.chdir(folder)
                out = io.StringIO()
                with patch.object(pr_ready, "run_repository_checks", self.stub_checks), \
                        contextlib.redirect_stdout(out):
                    self.assertEqual(pr_ready.main([]), 0)
                self.assertEqual(len(out.getvalue().strip().splitlines()), 4)
                self.assertEqual(self.check_roots, [self.root])

    def test_a_missing_remote_branch_fails(self):
        git(self.root, "push", "-q", "origin", "--delete", "1-feature")
        code, out, _ = self.run_command()
        self.assertEqual(code, 1)
        self.assertIn("not pushed", out)

    def test_failing_repository_checks_fail_and_name_the_check(self):
        self.checks = (1, "unit tests ok\nFAIL: roadmap format\n")
        code, out, _ = self.run_command()
        self.assertEqual(code, 1)
        self.assertIn("roadmap format", out)

    def test_the_failing_repository_checks_output_is_shown_to_the_user(self):
        self.checks = (1, "== unit tests\nFAIL: roadmap format\n")
        _, _, err = self.run_command()
        self.assertEqual(["== unit tests", "FAIL: roadmap format"], self.lines(err))

    def test_passing_repository_checks_print_no_output(self):
        self.checks = (0, "== unit tests\nall good\n")
        _, out, err = self.run_command()
        self.assertEqual("", err)
        self.assertNotIn("all good", out)

    def test_the_repository_checks_run_in_the_repository_root(self):
        self.run_command()
        self.assertEqual(self.check_roots, [self.root])

    def test_the_real_repository_checks_run_with_the_root_as_working_folder(self):
        script = self.root / "scripts"
        script.mkdir()
        (script / "repository_checks.py").write_text(
            "import os\nprint(os.getcwd())\n", encoding="utf-8")
        code, output = pr_ready.run_repository_checks(self.root)
        self.assertEqual(code, 0)
        self.assertEqual(Path(output.strip()).resolve(), self.root)

    def test_the_failed_check_is_the_last_line_not_a_unittest_failure(self):
        self.checks = (1, "== unit tests\nFAIL: test_x (scripts.test_x.T.test_x)\n"
                          "FAIL: unit tests\n")
        _, out, _ = self.run_command()
        self.assertIn("repository_checks.py failed: unit tests", out)
        self.assertNotIn("test_x", out)

    def test_the_real_child_output_is_merged_and_read_from_its_last_line(self):
        script = self.root / "scripts"
        script.mkdir()
        (script / "repository_checks.py").write_text(
            "import sys\nprint('FAIL: test_x (a.b)', flush=True)\n"
            "print('FAIL: unit tests', file=sys.stderr)\nsys.exit(1)\n", encoding="utf-8")
        code, output = pr_ready.run_repository_checks(self.root)
        self.assertEqual(code, 1)
        self.assertEqual(output.strip().splitlines(), ["FAIL: test_x (a.b)", "FAIL: unit tests"])

    def test_the_captured_output_is_printed_without_control_characters(self):
        self.checks = (1, "bad \x1b[2K line\nFAIL: unit tests\n")
        _, out, err = self.run_command()
        self.assertNotIn("\x1b", err)
        self.assertEqual(["bad \\x1b[2K line", "FAIL: unit tests"], self.lines(err))
        self.assertIn("repository checks: FAIL: repository_checks.py failed: unit tests", out)

    def test_git_merge_base_failing_with_a_code_other_than_0_or_1_exits_2(self):
        with patch.object(pr_ready, "MAIN_REF", "origin/no-such-branch"):
            code, out, err = self.run_command()
        self.assertEqual(code, 2)
        self.assertIn("git merge-base failed", err)
        self.assertEqual(["committed: ok"], self.lines(out))

    def test_every_failing_check_gets_its_own_line(self):
        (self.root / "loose.txt").write_text("x", encoding="utf-8")
        self.checks = (1, "FAIL: unit tests\n")
        code, out, _ = self.run_command()
        self.assertEqual(code, 1)
        self.assertEqual(sum("FAIL" in line for line in self.lines(out)), 2)

    def test_git_that_cannot_fetch_exits_2(self):
        git(self.root, "remote", "set-url", "origin", str(self.base / "missing.git"))
        code, out, err = self.run_command()
        self.assertEqual(code, 2)
        self.assertIn("git fetch", err)

    def test_outside_a_repository_exits_2(self):
        code, _, err = self.run_command(root=self.base / "nowhere")
        self.assertEqual(code, 2)


if __name__ == "__main__":
    unittest.main()
