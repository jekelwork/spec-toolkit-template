import importlib.util
import io
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch


sys.path.insert(0, str(Path(__file__).resolve().parent))  # for `python3 -m unittest scripts.test_clarify_record`
SCRIPT_PATH = Path(__file__).with_name("clarify_record.py")
SPEC = importlib.util.spec_from_file_location("clarify_record", SCRIPT_PATH)
clarify_record = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(clarify_record)

TODAY = "2026-12-11"
SPEC_TEXT = """# Feature Specification: Boards

**Feature Branch**: `005-boards`

**Created**: 2026-12-01

**Input**: User description: "boards"

## User Scenarios & Testing

Text.
"""


class ClarifyRecordTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.feature = Path(directory.name) / "specs" / "005-boards"
        self.feature.mkdir(parents=True)
        self.spec = self.feature / "spec.md"
        self.spec.write_text(SPEC_TEXT)

    def run_script(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with patch("sys.stdout", out), patch("sys.stderr", err), patch.object(
            clarify_record, "today", return_value=TODAY
        ):
            code = clarify_record.main([str(self.feature), *args])
        return code, out.getvalue(), err.getvalue()

    def test_adds_none_section_after_the_header_block(self):
        code, _, err = self.run_script("--apply")

        self.assertEqual(0, code, err)
        text = self.spec.read_text()
        self.assertIn(
            '**Input**: User description: "boards"\n\n## Clarifications\n\n'
            f"- None (no questions, {TODAY})\n\n## User Scenarios & Testing",
            text,
        )

    def test_spike_adds_skipped_line(self):
        self.run_script("--spike", "--apply")

        self.assertIn(f"- Skipped (spike, per user, {TODAY})", self.spec.read_text())

    def test_second_run_changes_nothing(self):
        self.run_script("--apply")
        first = self.spec.read_text()

        code, out, _ = self.run_script("--apply")

        self.assertEqual(0, code)
        self.assertEqual(first, self.spec.read_text())
        self.assertEqual(1, first.count("## Clarifications"))
        self.assertIn("already", out)

    def test_existing_section_is_left_alone_even_with_spike(self):
        existing = SPEC_TEXT.replace(
            "## User", "## Clarifications\n\n### Session 2026-12-02\n\n- Q: x? → A: y.\n\n## User"
        )
        self.spec.write_text(existing)

        self.run_script("--spike", "--apply")

        self.assertEqual(existing, self.spec.read_text())

    def test_a_heading_inside_a_code_fence_does_not_count(self):
        fenced = SPEC_TEXT + "\n```\n## Clarifications\n```\n"
        self.spec.write_text(fenced)

        self.run_script("--apply")

        self.assertIn("- None (no questions", self.spec.read_text())

    def test_without_apply_prints_and_writes_nothing(self):
        code, out, _ = self.run_script()

        self.assertEqual(0, code)
        self.assertEqual(SPEC_TEXT, self.spec.read_text())
        self.assertIn(f"- None (no questions, {TODAY})", out)

    def test_crlf_line_endings_are_kept(self):
        self.spec.write_bytes(SPEC_TEXT.replace("\n", "\r\n").encode())

        self.run_script("--apply")

        data = self.spec.read_bytes()
        self.assertNotIn(b"\r\r", data)
        self.assertEqual(data.count(b"\n"), data.count(b"\r\n"))
        self.assertIn(b"## Clarifications\r\n\r\n- None (no questions", data)

    def test_missing_spec_fails(self):
        self.spec.unlink()

        code, _, err = self.run_script("--apply")

        self.assertEqual(1, code)
        self.assertIn("spec.md", err)


if __name__ == "__main__":
    unittest.main()
