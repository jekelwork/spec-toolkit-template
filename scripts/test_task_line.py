"""The shared task line reader. The scripts that use it are tested in their own test files."""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from task_line import TaskLine, is_malformed_task_line, read_task_line  # noqa: E402


class ReadTaskLineTest(unittest.TestCase):
    def test_reads_id_done_and_text(self):
        self.assertEqual(TaskLine("T001", False, "[P] [US1] Write `scripts/test_x.py`"),
                         read_task_line("- [ ] T001 [P] [US1] Write `scripts/test_x.py`"))
        self.assertEqual(TaskLine("T002", True, "Done thing"), read_task_line("- [x] T002 Done thing"))
        self.assertEqual(TaskLine("T003", True, "Done thing"), read_task_line("- [X] T003 Done thing"))

    def test_accepts_star_bullets(self):
        self.assertEqual(TaskLine("T007", False, "Open thing"), read_task_line("* [ ] T007 Open thing"))

    def test_accepts_longer_ids_and_a_line_ending(self):
        self.assertEqual(TaskLine("T1234", False, "Thing"), read_task_line("- [ ] T1234\tThing  \n"))
        self.assertEqual(TaskLine("T001", False, "Thing"), read_task_line("- [ ] T001   Thing"))

    def test_text_may_be_empty(self):
        self.assertEqual(TaskLine("T001", False, ""), read_task_line("- [ ] T001"))

    def test_other_lines_are_not_tasks(self):
        for line in (
            "",
            "# Tasks",
            "- [ ] T01 two digits",  # Spec Kit writes T001
            "- [ ] T001x not an id",
            "- [ ] T001: no space after the id",
            "  - [ ] T001 indented",
            "+ [ ] T001 other bullet",
            "-[ ] T001 no space after the bullet",
            "- [] T001 no box",
            "- [y] T001 other mark",
            "- [ ] Write a test (no id)",
        ):
            with self.subTest(line=line):
                self.assertIsNone(read_task_line(line))


class IsMalformedTaskLineTest(unittest.TestCase):
    def test_a_line_that_starts_like_a_task_but_is_not_one_is_malformed(self):
        for line in ("- [ ] T01 two digits", "* [x] T001: colon", "- [ ] T001x letter"):
            with self.subTest(line=line):
                self.assertTrue(is_malformed_task_line(line))

    def test_task_lines_and_other_lines_are_not_malformed(self):
        for line in ("- [ ] T001 a task", "- [ ] Write a test", "  - [ ] T01 indented", "# T001"):
            with self.subTest(line=line):
                self.assertFalse(is_malformed_task_line(line))


if __name__ == "__main__":
    unittest.main()
