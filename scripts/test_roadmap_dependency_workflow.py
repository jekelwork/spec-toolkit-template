import json
import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import blast_radius  # noqa: E402
from spec_kit_hooks import read_hook_entries  # noqa: E402
from skill_text_helpers import remove_phrase  # noqa: E402


ROOT = Path(__file__).resolve().parent.parent


class RoadmapDependencyWorkflowTest(unittest.TestCase):
    def test_third_party_roadmap_extension_is_removed(self):
        registry = json.loads(
            (ROOT / ".specify/extensions/.registry").read_text(encoding="utf-8")
        )
        self.assertNotIn("roadmap", registry["extensions"])
        self.assertFalse((ROOT / ".specify/extensions/roadmap").exists())
        for skill in (
            "speckit-roadmap-write",
            "speckit-roadmap-brief",
            "speckit-roadmap-debrief",
            "speckit-roadmap-sync",
        ):
            with self.subTest(skill=skill):
                self.assertFalse((ROOT / ".agents/skills" / skill).exists())

    def test_agent_derives_the_feature_directory(self):
        # Issue #61: the agent derives specs/<id>-<slug> from the roadmap
        # entry and passes it explicitly; the user is never asked to set it.
        def flat(path):
            return " ".join((ROOT / path).read_text(encoding="utf-8").split())

        entry_skill = flat(".agents/skills/roadmap-entry-check/SKILL.md")
        self.assertIn(
            "Derive an explicit `SPECIFY_FEATURE_DIRECTORY=specs/NNN-<slug>` from the "
            "roadmap entry the user or issue names",
            entry_skill,
        )
        self.assertIn("do not ask the user to set it", entry_skill)
        self.assertNotIn("from the user or issue instructions", entry_skill)
        # The slug rule and its example must match roadmap_issues.slugify,
        # which the sync uses.
        self.assertIn(
            "every run of characters other than `a-z` and `0-9` replaced by one hyphen",
            entry_skill,
        )
        self.assertIn('"Don\'t panic" becomes `don-t-panic`', entry_skill)
        sys.path.insert(0, str(ROOT / "scripts"))
        try:
            import roadmap_issues
        finally:
            sys.path.pop(0)
        self.assertEqual(roadmap_issues.slugify("Don't panic"), "don-t-panic")

        # This rule is not in AGENTS.md: the skill above is where it now lives,
        # and scripts/check_roadmap_spec_ids.py checks the directory names.
        self.assertTrue((ROOT / "scripts/check_roadmap_spec_ids.py").is_file())

        # docs/bootstrap.md is pinned by test_bootstrap_guide_safety.py.
        self.assertIn("derived by the agent from the entry", flat("docs/spec-workflow.md"))

    def test_exactly_three_roadmap_hooks_are_registered(self):
        skill = ROOT / ".agents/skills/roadmap-dependency-check/SKILL.md"
        self.assertTrue(skill.is_file(), f"Missing guard skill: {skill}")
        self.assertIn("name: roadmap-dependency-check", skill.read_text(encoding="utf-8"))

        entry_skill = ROOT / ".agents/skills/roadmap-entry-check/SKILL.md"
        self.assertTrue(entry_skill.is_file(), f"Missing entry check skill: {entry_skill}")
        self.assertIn("name: roadmap-entry-check", entry_skill.read_text(encoding="utf-8"))

        writer_skill = ROOT / ".agents/skills/roadmap-write/SKILL.md"
        self.assertTrue(writer_skill.is_file(), f"Missing roadmap writer skill: {writer_skill}")
        self.assertIn("name: roadmap-write", writer_skill.read_text(encoding="utf-8"))

        events = read_hook_entries(ROOT / ".specify/extensions.yml")
        roadmap_hooks = [
            (event, hook)
            for event, hooks in events.items()
            for hook in hooks
            if hook.get("command", "").startswith(("roadmap.", "roadmap-"))
        ]
        self.assertEqual(
            {(event, hook["command"]) for event, hook in roadmap_hooks},
            {
                ("before_specify", "roadmap-entry.check"),
                ("before_implement", "roadmap-dependency.check"),
                ("after_constitution", "roadmap.write"),
            },
        )

        entry = events["before_specify"][0]
        self.assertEqual(entry.get("enabled"), "true")
        self.assertEqual(entry.get("optional"), "false")
        self.assertEqual(entry.get("priority"), "5")
        dependency = events["before_implement"][0]
        self.assertEqual(dependency.get("enabled"), "true")
        self.assertEqual(dependency.get("optional"), "false")
        writer = events["after_constitution"][0]
        self.assertEqual(writer.get("enabled"), "true")
        self.assertEqual(writer.get("optional"), "true")
        self.assertEqual(
            [hook["command"] for hook in events["before_tasks"]],
            ["plan-merged.check"],
        )
        self.assertEqual(
            [hook["command"] for hook in events["after_specify"]],
            ["speckit.clarify"],
        )
        self.assertEqual(
            [hook["command"] for hook in events["after_tasks"]],
            ["speckit.analyze"],
        )
        self.assertEqual(
            [hook["command"] for hook in events["after_implement"]],
            ["code-review-and-quality"],
        )

        for event in ("before_clarify", "before_plan", "before_tasks",
                      "before_analyze", "before_converge"):
            self.assertFalse(
                any(hook.get("command") == "roadmap-dependency.check"
                    for hook in events.get(event, [])),
                event,
            )
        self.assertFalse(
            any(hook.get("command", "").startswith("speckit.roadmap.")
                for hooks in events.values() for hook in hooks)
        )

    def test_direct_work_and_delegation_require_the_guard(self):
        instructions = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
        guard = next(
            line for line in instructions.splitlines()
            if line.startswith("- **Check roadmap dependencies before implementing")
        )
        self.assertIn("roadmap-dependency-check", guard)
        for action in ("branch", "In Progress", "launching agents"):
            self.assertIn(action, guard)
        self.assertIn("Phase", guard)
        self.assertIn("acknowledges", guard)
        skill = (ROOT / ".agents/skills/roadmap-dependency-check/SKILL.md").read_text()
        self.assertNotIn("proceed with planning 005", skill)
        self.assertIn("Phase/implementation", skill)
        scenarios = (ROOT / "scripts/README.md").read_text()
        self.assertNotIn("**Blocked specification:**", scenarios)
        self.assertIn("**Blocked implementation:**", scenarios)

        implementer = (ROOT / "agent-definitions/tdd-implementer.md").read_text(encoding="utf-8")
        self.assertIn("roadmap-dependency.check", implementer)
        self.assertIn("require the caller's", implementer)
        self.assertIn("explicit", implementer)


RECHECK_SKILL = ROOT / ".agents/skills/roadmap-dependency-check/SKILL.md"
RECHECK_HEADING = "Collision recheck"
RECHECK_PHRASES = (
    "After the dependency result, run the collision recheck",
    "python3 scripts/blast_radius.py recheck --feature <feature dir>",
    "Show its output to the user as a warning",
    "Never add it to the blocker set and never ask for an acknowledgement because of it",
    "If it exits 1, fix the feature directory and run it again; if it still exits 1, show the "
    "message and continue",
    "If it exits 2, report \"recheck could not run\" with its message and continue",
    "it does not stop the check",
)


def recheck_errors(text):
    found = re.search(rf"^## {RECHECK_HEADING}\n(.*?)(?=^## |\Z)", text, re.M | re.S)
    if not found:
        return [f"the skill has no '## {RECHECK_HEADING}' section"]
    flat = " ".join(found.group(1).split())
    return [f"the recheck step lacks {p!r}" for p in RECHECK_PHRASES if " ".join(p.split()) not in flat]


class RecheckStepTest(unittest.TestCase):
    def setUp(self):
        self.text = RECHECK_SKILL.read_text(encoding="utf-8")

    def test_the_skill_has_the_recheck_step(self):
        self.assertEqual([], recheck_errors(self.text))

    def test_every_phrase_is_guarded(self):
        for phrase in RECHECK_PHRASES:
            with self.subTest(phrase=phrase):
                self.assertTrue(recheck_errors(remove_phrase(self.text, phrase)), phrase)

    def test_a_missing_section_is_reported(self):
        self.assertTrue(recheck_errors(self.text.replace(f"## {RECHECK_HEADING}", "## Other")))

    def test_the_step_comes_after_the_dependency_result(self):
        self.assertGreater(self.text.index(f"## {RECHECK_HEADING}"),
                           self.text.index("## Stop or obtain an informed override"))

    def test_the_command_is_the_one_the_parser_accepts(self):
        args = blast_radius.build_parser().parse_args(["recheck", "--feature", "specs/008-x"])
        self.assertEqual("specs/008-x", args.feature)

    def test_the_recheck_never_joins_the_blocker_set(self):
        section = re.search(rf"^## {RECHECK_HEADING}\n(.*?)(?=^## |\Z)", self.text, re.M | re.S).group(1)
        self.assertNotIn("override", section.lower())
        self.assertNotIn("stop and", section.lower())


if __name__ == "__main__":
    unittest.main()
