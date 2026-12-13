"""Tests for repository_checks.py (019 FR-019, contract pr-ready-cli.md).

The command runner is replaced by a fake, so no check really runs.
"""

import contextlib
import io
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))

import repository_checks  # noqa: E402

STATE = repository_checks.STATE_COMMAND


class FakeRun:
    """Records the commands; `state` answers the bootstrap-state query, `failing` names scripts
    (or `node`) whose command fails."""

    def __init__(self, state="uninitialized", failing=()):
        self.state, self.failing, self.calls, self.captured = state, set(failing), [], []

    def __call__(self, argv, capture=False):
        self.calls.append(argv)
        if capture:
            self.captured.append(argv)
        if argv == STATE:
            return 0 if self.state is not None else 1, f"{self.state}\n"
        name = Path(argv[1]).name if len(argv) > 1 else argv[0]
        return (1 if name in self.failing or argv[0] in self.failing else 0), ""

    def scripts(self):
        return [Path(argv[1]).name if argv[0] == sys.executable else argv[0]
                for argv in self.calls if argv != STATE]


def run_checks(fake, template=False, node=True, env=None):
    output = io.StringIO()
    with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
        code = repository_checks.run_checks(
            template, run=fake, which=lambda name: "/usr/bin/node" if node else None,
            env=env or {})
    return code, output.getvalue()


class CommandListTest(unittest.TestCase):
    def test_runs_the_commands_in_order(self):
        fake = FakeRun(state="initialized")
        code, _ = run_checks(fake)
        self.assertEqual(code, 0)
        self.assertEqual(fake.scripts(), [
            "node", "-m", "check_roadmap.py", "project_context.py", "agent_setup.py"])
        self.assertIn([sys.executable, "-m", "unittest", "discover", "-s", "scripts", "-p", "test_*.py"],
                      fake.calls)

    def test_stops_at_the_first_failure_and_names_it(self):
        fake = FakeRun(state="initialized", failing={"check_roadmap.py"})
        code, output = run_checks(fake)
        self.assertEqual(code, 1)
        self.assertNotIn("agent_setup.py", fake.scripts())
        self.assertIn("FAIL: roadmap format", output)

    def test_a_failing_first_command_runs_nothing_else(self):
        fake = FakeRun(failing={"node"})
        code, output = run_checks(fake)
        self.assertEqual(code, 1)
        self.assertEqual(fake.scripts(), ["node"])
        self.assertIn("FAIL: secret-scanner tests", output)


class SecretScannerTest(unittest.TestCase):
    def test_is_skipped_without_node(self):
        fake = FakeRun()
        code, output = run_checks(fake, node=False)
        self.assertEqual(code, 0)
        self.assertNotIn("node", fake.scripts())
        self.assertIn("skipped: secret-scanner tests", output)
        self.assertIn("Node", output)


class GitHubActionsTest(unittest.TestCase):
    CI = {"GITHUB_ACTIONS": "true"}

    def test_missing_node_fails_in_github_actions(self):
        fake = FakeRun()
        code, output = run_checks(fake, node=False, env=self.CI)
        self.assertEqual(code, 1)
        self.assertEqual(fake.scripts(), [])
        self.assertIn("::error::", output)
        self.assertIn("FAIL: secret-scanner tests", output)

    def test_annotations_are_used_only_in_github_actions(self):
        _, plain = run_checks(FakeRun(), node=False)
        self.assertNotIn("::", plain)
        _, ci = run_checks(FakeRun(), env=self.CI)
        self.assertIn("::notice::", ci)  # the roadmap check is skipped before bootstrap
        code, ci = run_checks(FakeRun(state="initialized"), template=True, env=self.CI)
        self.assertEqual(code, 1)
        self.assertIn("::error::This template repository must stay uninitialized", ci)
        self.assertEqual(ci.strip().splitlines()[-1], "FAIL: template stays uninitialized")

    def test_the_last_line_names_the_failed_check_in_both_modes(self):
        for env in ({}, self.CI):
            code, output = run_checks(FakeRun(state="initialized", failing={"agent_setup.py"}),
                                      env=env)
            self.assertEqual(code, 1)
            self.assertEqual(output.strip().splitlines()[-1], "FAIL: agent setup")


class TemplateOnlyTest(unittest.TestCase):
    def test_the_template_step_runs_only_with_the_template_option(self):
        fake = FakeRun(state="uninitialized")
        run_checks(fake, template=False)
        self.assertEqual(fake.calls.count(STATE), 2)  # roadmap and context steps only
        fake = FakeRun(state="uninitialized")
        run_checks(fake, template=True)
        self.assertEqual(fake.calls.count(STATE), 3)

    def test_an_initialized_template_fails_and_names_the_files(self):
        code, output = run_checks(FakeRun(state="initialized"), template=True)
        self.assertEqual(code, 1)
        self.assertIn("must stay uninitialized", output)
        for name in ("project-context.toml", "ROADMAP.md", "constitution", "specs/"):
            self.assertIn(name, output)

    def test_an_initialized_repository_passes_without_the_option(self):
        self.assertEqual(run_checks(FakeRun(state="initialized"))[0], 0)

    def test_the_template_step_runs_before_the_roadmap_check(self):
        fake = FakeRun(state="uninitialized")
        run_checks(fake, template=True)
        self.assertEqual(fake.calls.index(STATE), 2)

    def test_an_uninitialized_template_passes(self):
        code, output = run_checks(FakeRun(state="uninitialized"), template=True)
        self.assertEqual(code, 0, output)
        self.assertNotIn("FAIL", output)

    def test_a_failing_state_query_fails_in_template_mode(self):
        code, output = run_checks(FakeRun(state=None), template=True)
        self.assertEqual(code, 1)
        self.assertIn("FAIL: template stays uninitialized", output)

    def test_unexpected_state_output_fails_in_template_mode(self):
        for state in ("UNINITIALIZED", "uninitialized ", "noise\nuninitialized", "", "yes"):
            with self.subTest(state=state):
                code, output = run_checks(FakeRun(state=state), template=True)
                self.assertEqual(code, 1)
                self.assertIn("Unexpected output", output)
                self.assertIn("FAIL: template stays uninitialized", output)


class StateDependentStepsTest(unittest.TestCase):
    def test_roadmap_and_context_checks_are_skipped_before_bootstrap(self):
        fake = FakeRun(state="uninitialized", failing={"check_roadmap.py", "project_context.py"})
        code, output = run_checks(fake)
        self.assertEqual(code, 0, output)
        self.assertNotIn("check_roadmap.py", fake.scripts())
        self.assertIn("skipped: roadmap format", output)
        self.assertIn("docs/bootstrap.md", output)

    def test_a_failing_context_check_fails_once_initialized(self):
        code, output = run_checks(FakeRun(state="initialized", failing={"project_context.py"}))
        self.assertEqual(code, 1)
        self.assertIn("FAIL: project context", output)

    def test_a_failing_state_query_fails(self):
        code, output = run_checks(FakeRun(state=None))
        self.assertEqual(code, 1)
        self.assertIn("FAIL: roadmap format", output)

    def test_unexpected_state_output_fails(self):
        for state in ("INITIALIZED", "initialized ", "noise\ninitialized", "", "yes"):
            with self.subTest(state=state):
                code, output = run_checks(FakeRun(state=state))
                self.assertEqual(code, 1)
                self.assertIn("Unexpected output", output)


    def test_the_context_check_hides_stdout_only(self):
        fake = FakeRun(state="initialized")
        run_checks(fake)
        context = [argv for argv in fake.calls if argv[1:] == ["scripts/project_context.py"]]
        self.assertEqual(len(context), 1)
        self.assertIn(context[0], fake.captured)  # stdout captured, so not shown
        roadmap = [argv for argv in fake.calls if argv[1:] == ["scripts/check_roadmap.py"]]
        self.assertNotIn(roadmap[0], fake.captured)


class RunCommandTest(unittest.TestCase):
    """The real runner, against stub scripts in a temporary root."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        (self.root / "scripts").mkdir()
        patcher = patch.object(repository_checks, "ROOT", self.root)
        patcher.start()
        self.addCleanup(patcher.stop)

    def stub(self, name, text):
        (self.root / "scripts" / name).write_text(text, encoding="utf-8")

    def test_runs_in_the_root_and_returns_the_exit_code(self):
        self.stub("a.py", "import os, sys\nprint(os.getcwd())\nsys.exit(3)\n")
        code, output = repository_checks.run_command([sys.executable, "scripts/a.py"], capture=True)
        self.assertEqual((code, output.strip()), (3, str(self.root)))

    def test_without_capture_the_output_is_not_returned(self):
        self.stub("a.py", "print('shown')\n")
        code, output = repository_checks.run_command([sys.executable, "scripts/a.py"])
        self.assertEqual((code, output), (0, ""))

    def test_capture_keeps_stdout_only(self):
        self.stub("a.py", "import sys\nprint('out')\nprint('err', file=sys.stderr)\n")
        _, output = repository_checks.run_command([sys.executable, "scripts/a.py"], capture=True)
        self.assertEqual(output.strip(), "out")

    def test_the_checks_run_end_to_end_against_stubs(self):
        for name in ("check_roadmap.py", "agent_setup.py"):
            self.stub(name, "pass\n")
        self.stub("project_context.py", "print('initialized')\n")
        steps = tuple(step for step in repository_checks.STEPS
                      if step[0] in ("roadmap format", "project context", "agent setup"))
        with patch.object(repository_checks, "STEPS", steps), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(repository_checks.run_checks(env={}), 0)
        self.stub("agent_setup.py", "raise SystemExit(1)\n")
        with patch.object(repository_checks, "STEPS", steps), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(repository_checks.run_checks(env={}), 1)


class CommandLineTest(unittest.TestCase):
    def test_template_option_is_parsed(self):
        seen = []
        original = repository_checks.run_checks
        repository_checks.run_checks = lambda template, **kw: seen.append(template) or 0
        self.addCleanup(setattr, repository_checks, "run_checks", original)
        self.assertEqual(repository_checks.main(["--template"]), 0)
        self.assertEqual(repository_checks.main([]), 0)
        self.assertEqual(seen, [True, False])


if __name__ == "__main__":
    unittest.main()
