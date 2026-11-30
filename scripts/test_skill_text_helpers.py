"""Tests for the rule -> file map and `rule_text` in `skill_text_helpers.py` (FR-019, research D11).

The map says in which file of the `bootstrap-guide` skill each guarded rule is stated; the guards
in `test_bootstrap_guide_safety.py` read the rule from that file.
"""

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from skill_text_helpers import (  # noqa: E402
    BOOTSTRAP_GUIDE_REFERENCES, BOOTSTRAP_GUIDE_RULE_FILES, rule_text, skill_text,
)

ALLOWED_FILES = {"SKILL.md", *(f"references/{name}.md" for name in BOOTSTRAP_GUIDE_REFERENCES)}


class RuleFileMapTest(unittest.TestCase):
    def test_every_rule_maps_to_the_core_or_one_reference_file(self):
        self.assertTrue(BOOTSTRAP_GUIDE_RULE_FILES)
        for rule, path in BOOTSTRAP_GUIDE_RULE_FILES.items():
            self.assertIn(path, ALLOWED_FILES, rule)


class RuleTextTest(unittest.TestCase):
    def test_returns_the_text_of_the_mapped_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            skill_dir = Path(tmp)
            (skill_dir / "references").mkdir()
            (skill_dir / "SKILL.md").write_text("core text\n")
            (skill_dir / "references" / "board.md").write_text("board text\n")
            files = {"loop": "SKILL.md", "token": "references/board.md"}
            self.assertEqual("core text\n", rule_text(skill_dir, files, "loop"))
            self.assertEqual("board text\n", rule_text(skill_dir, files, "token"))

    def test_skill_text_joins_the_core_and_every_reference_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            skill_dir = Path(tmp)
            (skill_dir / "references").mkdir()
            (skill_dir / "SKILL.md").write_text("core\n")
            self.assertEqual("core\n", skill_text(skill_dir))
            (skill_dir / "references" / "b.md").write_text("b\n")
            (skill_dir / "references" / "a.md").write_text("a\n")
            self.assertEqual("core\n\na\n\nb\n", skill_text(skill_dir))

    def test_an_unmapped_rule_is_an_error(self):
        with self.assertRaises(KeyError):
            rule_text(Path("."), {"loop": "SKILL.md"}, "other")

    def test_a_missing_mapped_file_is_an_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(FileNotFoundError):
                rule_text(Path(tmp), {"loop": "references/board.md"}, "loop")


if __name__ == "__main__":
    unittest.main()
