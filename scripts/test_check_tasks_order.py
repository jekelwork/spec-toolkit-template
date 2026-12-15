import importlib.util
import io
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


SCRIPT_PATH = Path(__file__).with_name("check_tasks_order.py")
SPEC = importlib.util.spec_from_file_location("check_tasks_order", SCRIPT_PATH)
order = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(order)


def tasks(*lines, heading="## Phase 1: Boards (User Story 1, Priority: P1)"):
    return "# Tasks\n\n" + heading + "\n\n" + "\n".join(lines) + "\n"


TEST_TASK = "- [ ] T001 [P] [US1] Write `scripts/test_boards.py`: boards are listed"
IMPL_TASK = "- [ ] T002 [US1] Implement `scripts/boards.py`"


class CheckTasksOrderTest(unittest.TestCase):
    def check(self, text):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "tasks.md"
            path.write_text(text)
            out, err = io.StringIO(), io.StringIO()
            with patch("sys.stdout", out), patch("sys.stderr", err):
                code = order.main([str(path)])
        return code, out.getvalue(), err.getvalue()

    def test_passes_when_the_test_task_comes_first(self):
        code, _, err = self.check(tasks(TEST_TASK, IMPL_TASK))

        self.assertEqual(0, code, err)

    def test_fails_when_implementation_comes_first_and_names_both_ids(self):
        impl = IMPL_TASK.replace("T002", "T001")
        test = TEST_TASK.replace("T001", "T002")

        code, _, err = self.check(tasks(impl, test))

        self.assertEqual(1, code)
        self.assertIn("T001", err)
        self.assertIn("T002", err)
        self.assertIn("User Story 1", err)

    def test_a_task_continued_on_following_lines_is_read_whole(self):
        test = "- [ ] T001 [P] [US1] Write the failing test\n  in `scripts/test_boards.py`"

        code, _, err = self.check(tasks(test, IMPL_TASK))

        self.assertEqual(0, code, err)
        self.assertNotIn("warning", err)  # the first line alone names no file

    def test_a_task_naming_its_file_in_a_continuation_line_is_classified_as_implementation(self):
        impl = "- [ ] T001 [US1] Implement the parser in\n  `scripts/parser.py`"
        test = TEST_TASK.replace("T001", "T002")

        code, _, err = self.check(tasks(impl, test))

        self.assertEqual(1, code)
        self.assertIn("implementation task T001", err)

    def test_untagged_tasks_in_a_phase_without_a_user_story_are_not_checked(self):
        impl = "- [ ] T002 Implement `scripts/boards.py`"
        test = "- [ ] T001 Write `scripts/test_boards.py`"
        text = tasks(impl, test, heading="## Phase 1: Setup")

        code, out, err = self.check(text)

        self.assertEqual(0, code, err)
        self.assertIn("no user-story Phase checked", out)
        self.assertNotIn("come before", out)

    def test_tasks_are_grouped_by_their_story_tag_even_in_a_phase_without_a_story_heading(self):
        impl = "- [ ] T001 [US1] Implement `scripts/boards.py`"
        test = "- [ ] T002 [US1] Write `scripts/test_boards.py`"

        code, _, err = self.check(tasks(impl, test, heading="## Phase 1: Engine"))

        self.assertEqual(1, code)
        self.assertIn("US1", err)

    def test_each_story_tag_in_one_phase_is_checked_on_its_own(self):
        lines = [
            "- [ ] T001 [US1] Write `scripts/test_a.py`",
            "- [ ] T002 [US2] Implement `scripts/b.py`",
            "- [ ] T003 [US1] Implement `scripts/a.py`",
            "- [ ] T004 [US2] Write `scripts/test_b.py`",
        ]

        code, _, err = self.check(tasks(*lines, heading="## Phase 1: Engine"))

        self.assertEqual(1, code)
        self.assertIn("T002", err)
        self.assertIn("T004", err)
        self.assertNotIn("T003 comes", err)

    def test_user_stories_in_the_heading_counts(self):
        code, _, _ = self.check(
            tasks(IMPL_TASK.replace("[US1] ", ""), TEST_TASK.replace("[P] [US1] ", ""),
                  heading="## Phase 1: User Stories 1 and 2")
        )

        self.assertEqual(1, code)

    def test_paths_without_backticks_are_read(self):
        impl = "- [ ] T001 [US1] Implement scripts/boards.py, which lists boards"
        test = "- [ ] T002 [US1] Write the test in scripts/test_boards.py."

        code, _, err = self.check(tasks(impl, test))

        self.assertEqual(1, code)
        self.assertIn("T001", err)

    def test_star_bullets_are_tasks(self):
        impl = "* [ ] T001 [US1] Implement `scripts/boards.py`"
        test = "* [ ] T002 [US1] Write `scripts/test_boards.py`"

        code, _, _ = self.check(tasks(impl, test))

        self.assertEqual(1, code)

    def test_a_line_that_looks_like_a_task_but_is_not_read_as_one_fails(self):
        impl = "- [ ] T010: [US1] Implement `scripts/boards.py`"

        code, _, err = self.check(tasks(impl, TEST_TASK))

        self.assertEqual(1, code)
        self.assertIn(":5: not read as a task", err)

    def test_the_word_test_must_be_outside_the_paths(self):
        impl = "- [ ] T001 [US1] Implement src/a.py (see test_a.py)"
        test = "- [ ] T002 [US1] Write a test in `tests/a.py`"

        code, _, err = self.check(tasks(impl, test))

        self.assertEqual(1, code)
        self.assertIn("T001", err)

    def test_a_test_task_without_a_test_path_is_not_classified(self):
        vague = "- [ ] T001 [US1] Add a test for scripts/foo.py"
        test = "- [ ] T002 [US1] Write a test in `tests/a.py`"

        code, _, err = self.check(tasks(vague, test, IMPL_TASK.replace("T002", "T003")))

        self.assertEqual(0, code, err)
        self.assertIn("warning: T001", err)

    def test_a_task_whose_first_file_is_a_test_file_is_a_test_task_without_the_word(self):
        impl = IMPL_TASK.replace("T002", "T001")
        test = "- [ ] T002 [US1] Write `scripts/test_boards.py`: boards are listed"

        code, _, err = self.check(tasks(impl, test))

        self.assertEqual(1, code)
        self.assertIn("T002", err)

    def test_a_task_whose_first_file_is_a_test_file_is_not_implementation(self):
        guards = (
            "- [ ] T001 [US1] Write failing guards in `scripts/test_x.py` for "
            "`python3 scripts/boards.py check`"
        )
        test = "- [ ] T002 [US1] Write `scripts/test_boards.py`"

        code, _, err = self.check(tasks(guards, test, IMPL_TASK.replace("T002", "T003")))

        self.assertEqual(0, code, err)

    def test_test_paths_of_other_languages_are_recognised(self):
        paths = (
            "web/a.spec.ts", "spec_helper/a_spec.rb", "web/__tests__/a.js", "spec/a.rb",
            "Tests/AppTests/BoardTests.swift", "src/Test/a.java", "src/main/BoardTest.java",
            "BoardTest.java", "BoardTests.swift",
        )
        for path in paths:
            with self.subTest(path=path):
                impl = "- [ ] T001 [US1] Implement `src/a.py`"
                test = f"- [ ] T002 [US1] Write `{path}`"

                code, _, err = self.check(tasks(impl, test))

                self.assertEqual(1, code, err)
                self.assertIn("T002", err)

    def test_names_that_only_end_in_test_letters_are_not_test_paths(self):
        for path in ("scripts/latest.py", "src/contest.py", "src/Attest.py"):
            with self.subTest(path=path):
                impl = f"- [ ] T001 [US1] Implement `{path}`"
                test = "- [ ] T002 [US1] Write `scripts/test_a.py`"

                code, _, err = self.check(tasks(impl, test))

                self.assertEqual(1, code, err)
                self.assertIn("implementation task T001", err)

    def test_a_capitalised_bare_name_is_not_a_path(self):
        vague = "- [ ] T001 [US1] Install Node.js"
        test = "- [ ] T002 [US1] Write a test in `tests/a.py`"

        code, _, err = self.check(tasks(vague, test))

        self.assertEqual(0, code, err)
        self.assertIn("warning: T001", err)

    def test_prints_a_summary_on_stdout_when_there_are_only_warnings(self):
        vague = "- [ ] T003 [US1] Tidy things up"

        code, out, _ = self.check(tasks(TEST_TASK, IMPL_TASK, vague))

        self.assertEqual(0, code)
        self.assertIn("1 user stories checked, 1 tasks not classified", out)

    def test_only_source_files_count_as_implementation(self):
        for path in ("config.yml", "data.json", "settings.toml", "docs/guide.md"):
            with self.subTest(path=path):
                other = f"- [ ] T001 [US1] Update `{path}`"
                code, _, err = self.check(tasks(other, TEST_TASK.replace("T001", "T002")))
                self.assertEqual(0, code, err)
                self.assertIn("T001", err)  # a warning: cannot classify

    def test_fixtures_testdata_and_fake_helpers_are_not_implementation(self):
        for path in ("evals/x/testdata/a.py", "tests/fixtures/a.py", "scripts/fake_github.py"):
            with self.subTest(path=path):
                other = f"- [ ] T001 [US1] Add `{path}`"
                code, _, err = self.check(tasks(other, TEST_TASK.replace("T001", "T002")))
                self.assertEqual(0, code, err)

    def test_each_phase_is_checked_on_its_own(self):
        second = "\n## Phase 2: Issues (User Story 2, Priority: P2)\n\n" + "\n".join(
            [TEST_TASK.replace("T001", "T003"), IMPL_TASK.replace("T002", "T004")]
        )

        code, _, err = self.check(tasks(TEST_TASK, IMPL_TASK) + second)

        self.assertEqual(0, code, err)

    def test_warns_about_a_task_it_cannot_classify_without_failing(self):
        vague = "- [ ] T003 [US1] Tidy things up"

        code, _, err = self.check(tasks(TEST_TASK, IMPL_TASK, vague))

        self.assertEqual(0, code)
        self.assertIn("T003", err)
        self.assertIn("warning", err.lower())

    def test_an_unclassifiable_task_does_not_hide_an_order_failure(self):
        vague = "- [ ] T000 [US1] Tidy things up"
        impl = IMPL_TASK.replace("T002", "T001")
        test = TEST_TASK.replace("T001", "T002")

        code, _, err = self.check(tasks(vague, impl, test))

        self.assertEqual(1, code)

    def test_test_paths_are_recognised_in_each_form(self):
        for path in ("scripts/test_a.py", "src/a_test.go", "tests/a.py", "web/a.test.ts"):
            with self.subTest(path=path):
                line = f"- [ ] T001 [US1] Write a test in `{path}`"
                impl = "- [ ] T002 [US1] Implement `src/a.py`"
                code, _, err = self.check(tasks(line, impl))
                self.assertEqual(0, code, err)

    def test_a_phase_with_only_implementation_tasks_passes(self):
        code, _, err = self.check(tasks(IMPL_TASK))

        self.assertEqual(0, code, err)

    def test_implementation_tasks_are_found_however_the_path_is_written(self):
        lines = (
            "- [ ] T001 [US1] Implement it in scripts/parser.py.",
            "- [ ] T001 [US1] Implement it in setup.py",
            "- [ ] T001 [US1] Implement it in src/app.config.js",
        )
        test = TEST_TASK.replace("T001", "T002")
        for first in lines:
            with self.subTest(first=first):
                code, _, err = self.check(tasks(first, test))

                self.assertEqual(1, code, err)
                self.assertIn("implementation task T001", err)

    def test_the_command_line_checks_the_file_it_is_given(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "tasks.md"
            path.write_text(tasks(IMPL_TASK.replace("T002", "T001"),
                                  TEST_TASK.replace("T001", "T002")))

            run = subprocess.run([sys.executable, str(SCRIPT_PATH), str(path)],
                                 capture_output=True, text=True)

        self.assertEqual(1, run.returncode)
        self.assertIn("T001", run.stderr)

    def test_missing_file_fails(self):
        with patch("sys.stderr", io.StringIO()):
            self.assertEqual(1, order.main(["/nonexistent/tasks.md"]))


if __name__ == "__main__":
    unittest.main()
