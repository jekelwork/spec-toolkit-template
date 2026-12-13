"""Tests for spec_kit_hooks.py (019 FR-022 to FR-024, research R11)."""

from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import spec_kit_hooks  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent

EVENTS = {
    "roadmap-entry.check": "before_specify",
    "speckit.clarify": "after_specify",
    "clarify-record.ensure": "after_clarify",
    "blast-radius.plan": "after_plan",
    "plan-merged.check": "before_tasks",
    "speckit.analyze": "after_tasks",
    "roadmap-dependency.check": "before_implement",
    "code-review-and-quality": "after_implement",
}


def hook_text(enabled="true", optional="false", skip=(), extra="", installed="installed: []"):
    events = {}
    for command, event in EVENTS.items():
        if command in skip:
            continue
        flags = {"enabled": enabled, "optional": optional}
        events.setdefault(event, []).append(
            f"    - extension: ext-{command}\n      command: {command}\n"
            f"      enabled: {flags['enabled']}\n      optional: {flags['optional']}\n"
            "      priority: 10\n      description: A hook.\n")
    body = "".join(f"  {event}:\n{''.join(items)}" for event, items in events.items())
    return f"hooks:\n{body}{extra}{installed}\nsettings:\n  auto_execute_hooks: true\n"


class SpecKitHooksTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def write(self, path, text=""):
        file = self.root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text, encoding="utf-8")

    def problems(self, text):
        self.write(".specify/extensions.yml", text)
        return spec_kit_hooks.find_problems(self.root)

    def test_reads_events_hooks_and_fields(self):
        self.write(".specify/extensions.yml", hook_text())
        events = spec_kit_hooks.read_hook_entries(self.root / ".specify/extensions.yml")
        self.assertEqual("clarify-record.ensure", events["after_clarify"][0]["command"])
        self.assertEqual("false", events["after_clarify"][0]["optional"])

    def test_duplicate_event_is_an_error(self):
        self.write(".specify/extensions.yml", hook_text(extra="  after_plan:\n"))
        with self.assertRaises(ValueError):
            spec_kit_hooks.read_hook_entries(self.root / ".specify/extensions.yml")

    def test_complete_hooks_pass(self):
        self.assertEqual([], self.problems(hook_text()))

    def test_every_mandatory_hook_is_listed_with_its_event(self):
        self.assertEqual(EVENTS, dict(spec_kit_hooks.MANDATORY_HOOKS))

    def test_hook_under_the_wrong_event_fails(self):
        text = hook_text().replace("  after_clarify:", "  after_plan_extra:", 1)
        problems = self.problems(text)
        self.assertEqual(1, len(problems), problems)
        self.assertIn("clarify-record.ensure", problems[0])
        self.assertIn("after_clarify", problems[0])
        self.assertIn("after_plan_extra", problems[0])

    def test_entries_outside_the_hooks_key_are_not_hooks(self):
        extra = ("other:\n  after_clarify:\n    - extension: x\n      command: speckit.clarify\n"
                 "      enabled: true\n      optional: false\n")
        problems = self.problems(hook_text(skip=("speckit.clarify",), extra=extra))
        self.assertEqual(1, len(problems), problems)
        self.assertIn("speckit.clarify", problems[0])

    def test_fields_after_a_non_event_line_do_not_belong_to_the_entry(self):
        text = hook_text(skip=("speckit.clarify",), extra=(
            "  after_specify:\n    - extension: x\n      command: speckit.clarify\n"
            "  note: here\n      enabled: true\n      optional: false\n"))
        problems = self.problems(text)
        self.assertTrue(any("speckit.clarify" in p and "enabled: true" in p for p in problems),
                        problems)

    def test_a_list_item_that_is_not_an_extension_is_unparseable(self):
        text = hook_text(extra="  after_foo:\n    - command: mine.run\n")
        problems = self.problems(text)
        self.assertEqual(1, len(problems), problems)
        self.assertIn("cannot read", problems[0])

    def test_each_missing_hook_fails_naming_it(self):
        for command in EVENTS:
            with self.subTest(command=command):
                problems = self.problems(hook_text(skip=(command,)))
                self.assertEqual(1, len(problems), problems)
                self.assertIn(command, problems[0])
                self.assertIn("missing", problems[0])

    def test_optional_hook_fails(self):
        problems = self.problems(hook_text(optional="true"))
        self.assertEqual(len(EVENTS), len(problems))
        self.assertIn("optional: false", problems[0])

    def test_disabled_hook_fails(self):
        problems = self.problems(hook_text(enabled="false"))
        self.assertEqual(len(EVENTS), len(problems))
        self.assertIn("enabled: true", problems[0])

    def test_a_condition_on_a_mandatory_hook_fails(self):
        text = hook_text().replace("command: plan-merged.check\n",
                                   "command: plan-merged.check\n      condition: never\n")
        problems = self.problems(text)
        self.assertEqual(1, len(problems), problems)
        self.assertIn("plan-merged.check", problems[0])
        self.assertIn("condition", problems[0])

    def test_an_empty_condition_passes(self):
        for empty in ("null", "Null", "NULL", "~", '""', "''", ""):
            with self.subTest(condition=empty):
                text = hook_text().replace(
                    "command: plan-merged.check\n",
                    f"command: plan-merged.check\n      condition: {empty}\n")
                self.assertEqual([], self.problems(text))

    def test_a_condition_on_an_adopter_hook_is_allowed(self):
        extra = ("  after_implement_extra:\n    - extension: mine\n      command: mine.run\n"
                 "      enabled: true\n      optional: true\n      condition: never\n")
        self.assertEqual([], self.problems(hook_text(extra=extra)))

    def test_adopter_hooks_are_allowed(self):
        extra = ("  after_implement_extra:\n    - extension: mine\n      command: mine.run\n"
                 "      enabled: true\n      optional: true\n")
        self.assertEqual([], self.problems(hook_text(extra=extra)))

    def test_missing_file_is_one_problem(self):
        problems = spec_kit_hooks.find_problems(self.root)
        self.assertEqual(1, len(problems))
        self.assertIn(".specify/extensions.yml", problems[0])

    def test_taskstoissues_skill_fails(self):
        self.write(".agents/skills/speckit-taskstoissues/SKILL.md", "x\n")
        problems = self.problems(hook_text())
        self.assertEqual(1, len(problems), problems)
        self.assertIn("taskstoissues", problems[0])
        self.assertIn(".agents/skills/speckit-taskstoissues", problems[0])

    def test_taskstoissues_extension_folder_fails(self):
        self.write(".specify/extensions/taskstoissues/extension.yml", "x\n")
        problems = self.problems(hook_text())
        self.assertEqual(1, len(problems), problems)
        self.assertIn(".specify/extensions/taskstoissues", problems[0])

    def test_taskstoissues_in_installed_list_fails(self):
        for installed in ("installed:\n  - speckit-taskstoissues", "installed: [taskstoissues]"):
            with self.subTest(installed=installed):
                problems = self.problems(hook_text(installed=installed))
                self.assertEqual(1, len(problems), problems)
                self.assertIn("installed", problems[0])

    def test_other_installed_extensions_pass(self):
        self.assertEqual([], self.problems(hook_text(installed="installed:\n  - roadmap-write")))

    def test_this_repository_passes(self):
        self.assertEqual([], spec_kit_hooks.find_problems(ROOT))


if __name__ == "__main__":
    unittest.main()
