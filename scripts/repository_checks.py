#!/usr/bin/env python3
"""Run the checks of the "Repository tools" CI job, in order, and stop at the first failure.

    python3 scripts/repository_checks.py [--template]

The Toolkit workflow's "Repository tools" job calls this, so the list exists once, and
`pr_ready.py` runs it before a pull request. `--template` adds the step that only the template
repository itself needs (the job passes it when `is_template` is true). The secret-scanner tests
are reported as skipped when Node is not installed.

Standard library only.
"""

import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parent.parent
PYTHON = sys.executable  # one interpreter for every step
STATE_COMMAND = [PYTHON, "scripts/project_context.py", "--bootstrap-state"]
NOT_INITIALIZED = "this repository is not initialized yet (no ROADMAP.md, project-context.toml, " \
                  "constitution or specs). See docs/bootstrap.md."


class Skip(Exception):
    """A step that has nothing to check here."""


def say(env, kind, text):
    """Print a message; GitHub Actions gets an annotation (`kind` is `error` or `notice`)."""
    print(f"::{kind}::{text}" if env.get("GITHUB_ACTIONS") else text)


def run_command(argv, capture=False):
    """Run a command in the repository root; return `(exit code, output)`."""
    # Only the output is captured: an error message still reaches the screen.
    result = subprocess.run(argv, cwd=ROOT, check=False, stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE if capture else None, text=True)
    return result.returncode, result.stdout if capture else ""


def read_state(run):
    """`initialized` or `uninitialized`; anything else is an error."""
    code, output = run(STATE_COMMAND, capture=True)
    state = output.rstrip("\n")
    if code != 0:
        raise ValueError("project_context.py --bootstrap-state failed.")
    if state not in ("initialized", "uninitialized"):
        raise ValueError(f"Unexpected output from project_context.py --bootstrap-state: "
                         f"'{state}' (expected initialized or uninitialized).")
    return state


def command_step(argv):
    def step(run, which, env):
        return run(argv)[0] == 0
    return step


def secret_scanner(run, which, env):
    if which("node") is None:
        if env.get("GITHUB_ACTIONS"):
            raise ValueError("Node.js is missing on the runner, so the secret-scanner tests "
                             "cannot run.")
        raise Skip("Node.js is not installed. Install the version in .nvmrc to run them.")
    return run(["node", "--test", "scripts/check-secrets.test.mjs"])[0] == 0


def template_stays_uninitialized(run, which, env):
    if read_state(run) == "initialized":
        say(env, "error", "This template repository must stay uninitialized: remove project-context.toml, "
              "ROADMAP.md, the constitution (.specify/memory/constitution.md) and specs/. Every "
              "repository created from the template would inherit them.")
        return False
    return True


def when_initialized(argv, quiet=False):
    def step(run, which, env):
        if read_state(run) != "initialized":
            raise Skip(NOT_INITIALIZED)
        return run(argv, capture=quiet)[0] == 0
    return step


# (name, step, template only), in the order the job runs them.
STEPS = (
    ("secret-scanner tests", secret_scanner, False),
    ("unit tests", command_step(
        [PYTHON, "-m", "unittest", "discover", "-s", "scripts", "-p", "test_*.py"]), False),
    ("template stays uninitialized", template_stays_uninitialized, True),
    ("roadmap format", when_initialized([PYTHON, "scripts/check_roadmap.py"]), False),
    ("project context",
     when_initialized([PYTHON, "scripts/project_context.py"], quiet=True), False),
    ("agent setup", command_step([PYTHON, "scripts/agent_setup.py", "check"]), False),
)


def run_checks(template=False, run=run_command, which=shutil.which, env=os.environ):
    """Run the steps in order; return 0, or 1 after the first failure (named on its last line)."""
    for name, step, template_only in STEPS:
        if template_only and not template:
            continue
        print(f"== {name}", flush=True)
        try:
            passed = step(run, which, env)
        except Skip as skip:
            say(env, "notice", f"skipped: {name}: {skip}")
            continue
        except ValueError as error:
            say(env, "error", str(error))
            passed = False
        if not passed:
            # Always the last line, plain: pr_ready.py reads it.
            print(f"FAIL: {name}")
            return 1
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--template", action="store_true",
                        help="also run the checks that only the template repository needs")
    return run_checks(parser.parse_args(argv).template)


if __name__ == "__main__":
    sys.exit(main())
