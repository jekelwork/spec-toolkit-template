#!/usr/bin/env python3
"""Make sure a feature's spec.md records that clarify ran (or was skipped for a spike).

    python3 scripts/clarify_record.py specs/<feature> [--spike] [--apply]

When spec.md has no `## Clarifications` section, adds one right after the header block:
`- None (no questions, <date>)`, or with --spike `- Skipped (spike, per user, <date>)`.
An existing section is left unchanged. Without --apply it only prints what it would add.
Exit 0: done or nothing to do. Exit 1: spec.md cannot be read or written.

Standard library only, besides the toolkit's own scripts.
"""

import argparse
import datetime
from pathlib import Path
import re
import sys

import blast_radius

HEADING = re.compile(r" {0,3}## Clarifications[ \t]*")
ANY_H2 = re.compile(r" {0,3}## \S")


def today():
    return datetime.date.today().isoformat()


def record_line(spike, date):
    if spike:
        return f"- Skipped (spike, per user, {date})"
    return f"- None (no questions, {date})"


def with_record(text, line):
    """`text` with the section added, or None when it already has one. A file whose line ends
    are all CRLF keeps them."""
    crlf = "\r\n" in text and text.count("\n") == text.count("\r\n")
    updated = add_section(text.replace("\r\n", "\n") if crlf else text, line)
    return updated.replace("\n", "\r\n") if crlf and updated is not None else updated


def add_section(text, line):
    lines = text.split("\n")
    fenced = blast_radius.fenced_lines(lines)
    outside = [i for i, value in enumerate(lines) if not fenced[i]]
    if any(HEADING.fullmatch(lines[i].rstrip("\r")) for i in outside):
        return None
    section = f"## Clarifications\n\n{line}\n"
    # The header block is everything before the first `##` heading.
    first = next((i for i in outside if ANY_H2.match(lines[i])), None)
    if first is None:
        gap = "" if text.endswith("\n\n") else "\n" if text.endswith("\n") else "\n\n"
        return f"{text}{gap}{section}"
    head = "\n".join(lines[:first]).rstrip("\n")
    rest = "\n".join(lines[first:])
    return f"{head}\n\n{section}\n{rest}" if head else f"{section}\n{rest}"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("feature_dir")
    parser.add_argument("--spike", action="store_true", help="record a skipped clarify (spike)")
    parser.add_argument("--apply", action="store_true", help="write spec.md (default: print only)")
    args = parser.parse_args(argv)
    path = Path(args.feature_dir) / "spec.md"
    try:
        text = path.read_bytes().decode("utf-8")
    except (OSError, UnicodeDecodeError) as error:
        print(f"Could not read {path}: {getattr(error, 'strerror', None) or 'not UTF-8 text'}",
              file=sys.stderr)
        return 1
    line = record_line(args.spike, today())
    updated = with_record(text, line)
    if updated is None:
        print(f"{path} already has a ## Clarifications section; nothing changed.")
        return 0
    if not args.apply:
        print(f"Would add to {path}:\n\n## Clarifications\n\n{line}")
        return 0
    try:
        path.write_bytes(updated.encode("utf-8"))
    except OSError as error:
        print(f"Could not write {path}: {error.strerror or error}", file=sys.stderr)
        return 1
    print(f"Added ## Clarifications to {path}: {line}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
