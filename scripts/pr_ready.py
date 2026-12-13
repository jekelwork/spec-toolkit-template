#!/usr/bin/env python3
"""Check the mechanical parts of "ready for a pull request" on the current branch.

    python3 scripts/pr_ready.py

Changes no files (it runs `git fetch origin` and the local checks). Prints one line per check,
`ok` or `FAIL: <reason>`. Exit 0: all pass. Exit 1: a check failed. Exit 2: Git cannot run.
The review (`code-reviewer`) comes after this passes. See
`specs/019-lean-agent-instructions-with-enforced-rules/contracts/pr-ready-cli.md`.

Standard library only, besides the toolkit's own scripts.
"""

import argparse
from pathlib import Path
import os
import subprocess
import sys

import display_text

MAIN_REF = "origin/main"


class GitError(Exception):
    """Git cannot run here (exit 2)."""


def git(root, *args):
    try:
        result = subprocess.run(["git", "-C", str(root), *args], capture_output=True,
                                encoding="utf-8", stdin=subprocess.DEVNULL, check=False,
                                env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
    except OSError as error:
        raise GitError(f"git cannot run: {error}") from None
    return result


def git_output(root, *args):
    result = git(root, *args)
    if result.returncode != 0:
        raise GitError(f"git {args[0]} failed: {result.stderr.strip()}")
    return result.stdout.strip()


def run_repository_checks(root):
    """Run `repository_checks.py`; return `(exit code, its output)`."""
    result = subprocess.run([sys.executable, str(Path(root) / "scripts/repository_checks.py")],
                            cwd=root, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            encoding="utf-8", stdin=subprocess.DEVNULL, check=False)
    return result.returncode, result.stdout


def check_committed(root, branch):
    changed = [line for line in git_output(root, "status", "--porcelain").splitlines() if line]
    if changed:
        return (f"{len(changed)} uncommitted change(s) (`git status` lists them). Commit them "
                "(a commit needs your approval) or remove them.")


def check_up_to_date(root, branch):
    result = git(root, "merge-base", "--is-ancestor", MAIN_REF, "HEAD")
    if result.returncode == 1:
        return (f"the branch lacks commits of {MAIN_REF}. Run `git merge {MAIN_REF}`; the merge "
                "needs approval like a commit.")
    if result.returncode != 0:
        raise GitError(f"git merge-base failed: {result.stderr.strip()}")


def check_pushed(root, branch):
    if not branch:
        return "HEAD is not on a branch. Check out the branch, then push it."
    head = git_output(root, "rev-parse", "HEAD")
    answer = git_output(root, "ls-remote", "origin", f"refs/heads/{branch}")
    remote = answer.split()[0] if answer else None
    if remote is None:
        return f"{branch} is not pushed to origin. Push it (needs approval)."
    if remote != head:
        both = f"origin has {remote}, HEAD is {head}"
        if git(root, "merge-base", "--is-ancestor", remote, "HEAD").returncode == 0:
            return f"{both}. The branch is ahead: push it (needs approval)."
        if git(root, "merge-base", "--is-ancestor", "HEAD", remote).returncode == 0:
            return f"{both}. The branch is behind origin: run `git pull --ff-only`."
        return (f"{both}. The branch and origin have diverged: merge `origin/{branch}` "
                "(needs approval like a commit), then push.")


def check_repository_checks(root, branch):
    code, output = run_repository_checks(root)
    if code == 0:
        return None
    # The last line is the failed check; unittest's own FAIL lines come before it.
    lines = [line for line in output.splitlines() if line.strip()]
    last = lines[-1] if lines else ""
    detail = last[len("FAIL: "):] if last.startswith("FAIL: ") else f"exit code {code}"
    print(display_text.printable_lines(output), file=sys.stderr)
    return f"repository_checks.py failed: {detail}"


CHECKS = (
    ("committed", check_committed),
    ("up to date with main", check_up_to_date),
    ("pushed", check_pushed),
    ("repository checks", check_repository_checks),
)


def ready(root):
    """Print one line per check; return the number of failures."""
    git_output(root, "fetch", "origin")
    branch = git_output(root, "branch", "--show-current")
    if branch == "main":
        print("branch: FAIL: pr_ready checks a pull request branch; you are on main. Check out "
              "the issue's branch.")
        return 1
    failures = 0
    for name, check in CHECKS:
        reason = check(root, branch)
        if reason:
            failures += 1
        print(display_text.printable_lines(f"{name}: " + (f"FAIL: {reason}" if reason else "ok")),
              flush=True)
    return failures


def main(argv=None, root=None):
    argparse.ArgumentParser(description=__doc__.split("\n\n")[0]).parse_args(argv)
    try:
        root = Path(root) if root else Path(git_output(Path.cwd(), "rev-parse", "--show-toplevel"))
        return 1 if ready(root) else 0
    except GitError as error:
        print(display_text.printable_lines(f"Error: {error}"), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
