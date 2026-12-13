#!/usr/bin/env python3
"""Enforce that a feature's spec and plan are merged before its tasks.md is created.

Subcommands:
  plan-merged --feature specs/<feature> [--ref origin/main]
      Local check used by the before_tasks hook: spec.md and plan.md must exist on the ref.
  pr-files [--allow-label LABEL] [--base-ref REF]
      CI check: reads "<status>\\t<path>" lines (GitHub PR files API) on stdin and fails when a
      PR adds a new specs/<feature>/tasks.md and either also changes that feature's spec.md or
      plan.md, or the feature's spec.md and plan.md are not yet on the base ref.
      The LABELS environment variable (comma separated PR labels) may carry the allow label.
  clarify-recorded
      CI check: reads "<status>\\t<path>" lines on stdin and fails when a PR adds a
      specs/<feature>/plan.md and that feature's spec.md has no "## Clarifications" section.
  blast-radius-section [--base-ref REF]
      CI check: reads "<status>\\t<path>" lines on stdin and fails when an added plan.md, or a
      modified one whose base version has the section, lacks a well formed "## Blast radius" section.
"""

import argparse
import os
import re
from pathlib import Path
import subprocess
import sys

import blast_radius

ALLOW_LABEL = "combined-spec-pr-approved"
DESIGN_FILES = ("spec.md", "plan.md")
ROOT = Path(__file__).resolve().parent.parent
PLAN_PATH = re.compile(r"(specs/[^/]+)/plan\.md")
NEW_STATUSES = ("added", "renamed", "copied")  # a file that is new at its path
CLARIFICATIONS = re.compile(r" {0,3}## Clarifications[ \t]*")


def classify_changes(changes):
    """Return (features adding a new tasks.md, features with spec.md or plan.md changes)."""
    added_tasks = set()
    design_changes = set()
    for status, path in changes:
        match = re.fullmatch(r"(specs/[^/]+)/(tasks\.md|spec\.md|plan\.md)", path)
        if not match:
            continue
        feature, name = match.groups()
        if name == "tasks.md" and status in NEW_STATUSES:
            added_tasks.add(feature)
        elif name in DESIGN_FILES:
            design_changes.add(feature)
    return added_tasks, design_changes


def find_combined_features(changes):
    """Return sorted feature paths whose new tasks.md shares a PR with spec.md or plan.md changes."""
    added_tasks, design_changes = classify_changes(changes)
    return sorted(added_tasks & design_changes)


def find_unmerged_plan_features(changes, base_ref):
    """Return {feature: missing files} for new tasks.md whose spec or plan is not on base_ref."""
    added_tasks, _ = classify_changes(changes)
    unmerged = {}
    for feature in sorted(added_tasks):
        missing = missing_on_ref(feature, base_ref)
        if missing:
            unmerged[feature] = missing
    return unmerged


def missing_on_ref(feature, ref):
    missing = []
    for name in DESIGN_FILES:
        result = subprocess.run(
            ["git", "cat-file", "-e", f"{ref}:{feature}/{name}"],
            capture_output=True,
        )
        if result.returncode != 0:
            missing.append(name)
    return missing


def run_plan_merged(args):
    subprocess.run(["git", "fetch", "--quiet", "origin", "main"], check=False)
    feature = args.feature.rstrip("/")
    missing = missing_on_ref(feature, args.ref)
    if not missing:
        print(f"{feature}: spec.md and plan.md are on {args.ref}. Tasks may be generated.")
        return 0
    print(
        f"{feature}: {', '.join(missing)} not found on {args.ref}.\n"
        "Merge the spec and plan pull request first\n"
        "(review per the constitution's Git workflow principle), pull main,\n"
        "then run /speckit-tasks on the Phase 1 implementation branch.\n"
        "Tasks do not go in the spec-and-plan pull request.",
        file=sys.stderr,
    )
    return 1


def run_pr_files(args):
    changes = []
    for line in sys.stdin.read().splitlines():
        status, _, path = line.partition("\t")
        if path:
            changes.append((status, path))
    combined = find_combined_features(changes)
    unmerged = find_unmerged_plan_features(changes, args.base_ref)
    if not combined and not unmerged:
        print("No new tasks.md lacks a merged spec and plan, or shares a pull request with them.")
        return 0
    labels = {label.strip() for label in os.environ.get("LABELS", "").split(",")}
    if args.allow_label in labels:
        features = sorted(set(combined) | set(unmerged))
        print(f"Allowed by label '{args.allow_label}': {', '.join(features)}")
        return 0
    if combined:
        print(
            f"New tasks.md added together with spec.md or plan.md for: {', '.join(combined)}.\n"
            "Merge the spec and plan in their own pull request first, then generate tasks on the\n"
            "Phase 1 implementation branch.",
            file=sys.stderr,
        )
    for feature, missing in unmerged.items():
        if feature in combined:
            continue
        print(
            f"New tasks.md for {feature}, but {', '.join(missing)} not found on {args.base_ref}.\n"
            "Merge the spec and plan pull request first.",
            file=sys.stderr,
        )
    print(f"For an approved exception, add the '{args.allow_label}' label.", file=sys.stderr)
    return 1


def read_changes():
    changes = []
    for line in sys.stdin.read().splitlines():
        status, _, path = line.partition("\t")
        if path:
            changes.append((status, path))
    return changes


def plans_with_status(changes, *statuses):
    """Feature paths whose plan.md has one of the statuses."""
    return sorted(
        match.group(1)
        for status, path in changes
        if status in statuses and (match := PLAN_PATH.fullmatch(path))
    )


def read_on_ref(ref, path):
    """The text of `path` on `ref`, or None when it is not there."""
    result = subprocess.run(["git", "show", f"{ref}:{path}"], capture_output=True)
    if result.returncode != 0:
        return None
    return result.stdout.decode("utf-8", errors="replace")


def has_clarifications(text):
    lines = text.split("\n")
    fenced = blast_radius.fenced_lines(lines)
    return any(
        not fenced[i] and CLARIFICATIONS.fullmatch(line.rstrip("\r"))
        for i, line in enumerate(lines)
    )


def run_clarify_recorded(args):
    failed = []
    for feature in plans_with_status(read_changes(), *NEW_STATUSES):
        spec = ROOT / feature / "spec.md"
        text = spec.read_text(encoding="utf-8", errors="replace") if spec.is_file() else ""
        if not has_clarifications(text):
            failed.append(feature)
    if not failed:
        print("Every added plan.md has a spec.md that records clarify.")
        return 0
    for feature in failed:
        print(
            f"{feature}/plan.md is added, but {feature}/spec.md has no ## Clarifications section.\n"
            f"Run clarify, or run: python3 scripts/clarify_record.py {feature} --apply\n"
            "(add --spike when the user said the work is a spike).",
            file=sys.stderr,
        )
    return 1


def section_problem(text):
    """Why the plan's Blast radius section is not good, or None."""
    lines = text.split("\n")
    bounds, reason = blast_radius.classify_block(
        lines, blast_radius.PLAN_SECTION_OPENINGS, blast_radius.PLAN_SECTION_LINES
    )
    if not bounds:
        return "has no ## Blast radius section ending in its provenance line"
    if reason:
        return f"has a Blast radius section that is {reason}"
    return None


def base_has_section(text):
    lines = text.split("\n")
    fenced = blast_radius.fenced_lines(lines)
    return any(
        not fenced[i] and blast_radius.HEADING.fullmatch(line.rstrip("\r"))
        for i, line in enumerate(lines)
    )


def run_blast_radius_section(args):
    changes = read_changes()
    to_check = plans_with_status(changes, *NEW_STATUSES)
    for feature in plans_with_status(changes, "modified", "changed"):
        base = read_on_ref(args.base_ref, f"{feature}/plan.md")
        if base is not None and base_has_section(base):
            to_check.append(feature)
    failed = False
    for feature in sorted(to_check):
        plan = ROOT / feature / "plan.md"
        text = plan.read_text(encoding="utf-8", errors="replace") if plan.is_file() else ""
        problem = section_problem(text)
        if problem:
            failed = True
            print(
                f"{feature}/plan.md {problem}.\n"
                "Run the blast-radius-plan skill (scripts/blast_radius.py plan-section); "
                "never edit the section by hand.",
                file=sys.stderr,
            )
    if not failed:
        print("Every checked plan.md has a well formed Blast radius section.")
    return 1 if failed else 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)

    merged = commands.add_parser("plan-merged")
    merged.add_argument("--feature", required=True)
    merged.add_argument("--ref", default="origin/main")
    merged.set_defaults(run=run_plan_merged)

    files = commands.add_parser("pr-files")
    files.add_argument("--allow-label", default=ALLOW_LABEL)
    files.add_argument("--base-ref", default="origin/main")
    files.set_defaults(run=run_pr_files)

    clarify = commands.add_parser("clarify-recorded")
    clarify.set_defaults(run=run_clarify_recorded)

    blast = commands.add_parser("blast-radius-section")
    blast.add_argument("--base-ref", default="origin/main")
    blast.set_defaults(run=run_blast_radius_section)

    args = parser.parse_args()
    sys.exit(args.run(args))


if __name__ == "__main__":
    main()
