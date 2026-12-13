#!/usr/bin/env python3
"""The one reader of `.specify/extensions.yml`, and the checks `agent_setup.py check` runs on it.

It reads only the subset Spec Kit writes (hooks as `- extension:` entries under an event, plus the
`installed:` list), so the toolkit needs no YAML library. Values stay text (`true`, `false`).
Checks: every hook the toolkit ships as mandatory is present, enabled, `optional: false`
and without a `condition` (adopters may add hooks), and no skill or extension named
`taskstoissues` is installed.
"""

from pathlib import Path
import re
import sys

EXTENSIONS_FILE = Path(".specify/extensions.yml")
# The hooks the toolkit ships as mandatory.
MANDATORY_HOOKS = {
    "roadmap-entry.check": "before_specify",
    "speckit.clarify": "after_specify",
    "clarify-record.ensure": "after_clarify",
    "blast-radius.plan": "after_plan",
    "plan-merged.check": "before_tasks",
    "speckit.analyze": "after_tasks",
    "roadmap-dependency.check": "before_implement",
    "code-review-and-quality": "after_implement",
}
FORBIDDEN_NAME = "taskstoissues"
# A `condition` the speckit skills treat as none; any other value makes them skip the hook.
EMPTY_CONDITIONS = {"", "null", "~", '""', "''"}

EVENT = re.compile(r"  ((?:before|after)_\w+):")
ENTRY = re.compile(r" {2,4}- extension: (\S+)")
LIST_ITEM = re.compile(r"\s+- .*")
FIELD = re.compile(r" {4,6}(command|condition|enabled|optional|priority): (.*)")
INSTALLED_ITEM = re.compile(r"\s+- (\S.*)")


def read_hook_entries(path):
    """`{event: [{"extension": ..., "command": ..., "enabled": "true", ...}]}`, from the top-level
    `hooks:` key only. Raises `ValueError` for an event that appears twice or a list item under
    `hooks:` that does not start with `extension:`."""
    events, event, entry, in_hooks = {}, None, None, False
    for number, line in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if not line.startswith(" "):  # a top-level key: only `hooks:` holds hooks
            in_hooks = line.rstrip() == "hooks:"
            event = entry = None
            continue
        if not in_hooks:
            continue
        match = EVENT.fullmatch(line)
        if match:
            event = match.group(1)
            if event in events:
                raise ValueError(f"Duplicate hook event: {event}")
            events[event], entry = [], None
            continue
        match = ENTRY.fullmatch(line)
        if match and event:
            entry = {"extension": match.group(1)}
            events[event].append(entry)
            continue
        if LIST_ITEM.fullmatch(line.rstrip()) and not line.lstrip().startswith("- extension:"):
            raise ValueError(f"cannot read line {number}: a list item under hooks: must start "
                             "with `extension:`")
        if len(line) - len(line.lstrip()) < 4:  # a key beside the events, not a hook field
            entry = None
            continue
        match = FIELD.fullmatch(line)
        if match and entry is not None:
            entry[match.group(1)] = match.group(2).strip()
    return events


def read_installed(path):
    """The names in the `installed:` list, block or `[a, b]` form."""
    names, inside = [], False
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        if line.startswith("installed:"):
            inline = line.partition(":")[2].strip()
            if inline.startswith("["):
                names += [n.strip().strip("'\"") for n in inline.strip("[]").split(",") if n.strip()]
            inside = not inline
        elif inside:
            match = INSTALLED_ITEM.fullmatch(line)
            if match:
                names.append(match.group(1).strip().strip("'\""))
            elif line.strip() and not line.startswith(" "):
                inside = False
    return names


def hook_problems(path):
    try:
        events = read_hook_entries(path)
    except ValueError as error:
        return [f"{EXTENSIONS_FILE}: {error}"]
    problems = []
    for command, expected in MANDATORY_HOOKS.items():
        found = [(event, hook) for event, entries in events.items() for hook in entries
                 if hook.get("command") == command]
        if not found:
            problems.append(f"{EXTENSIONS_FILE}: the mandatory hook {command} is missing.")
        for event, hook in found:
            if event != expected:
                problems.append(f"{EXTENSIONS_FILE}: the mandatory hook {command} is under "
                                f"{event}; it must be under {expected}.")
                continue
            if hook.get("enabled") != "true":
                problems.append(f"{EXTENSIONS_FILE}: the mandatory hook {command} must be "
                                "`enabled: true`.")
            if hook.get("optional") != "false":
                problems.append(f"{EXTENSIONS_FILE}: the mandatory hook {command} must be "
                                "`optional: false`.")
            if hook.get("condition", "").lower() not in EMPTY_CONDITIONS:
                problems.append(f"{EXTENSIONS_FILE}: the mandatory hook {command} must have no "
                                "`condition`: the skills skip a hook that has one.")
    return problems


def forbidden_problems(root, extensions_file):
    found = []
    for folder in (".agents/skills", ".specify/extensions"):
        directory = root / folder
        if directory.is_dir():
            found += [f"{folder}/{child.name}" for child in sorted(directory.iterdir())
                      if FORBIDDEN_NAME in child.name.lower()]
    if extensions_file.is_file():
        found += [f"the installed list of {EXTENSIONS_FILE} ({name})"
                  for name in read_installed(extensions_file) if FORBIDDEN_NAME in name.lower()]
    return [f"{place} has `{FORBIDDEN_NAME}` in its name: the toolkit does not turn tasks into "
            "issues (the Phase issues come from the roadmap sync). Remove it." for place in found]


def find_problems(root):
    root = Path(root)
    file = root / EXTENSIONS_FILE
    if not file.is_file():
        return [f"{EXTENSIONS_FILE} is missing."] + forbidden_problems(root, file)
    return hook_problems(file) + forbidden_problems(root, file)


def main(argv=None):
    problems = find_problems(Path(argv[0]) if argv else Path.cwd())
    for problem in problems:
        print(f"::error::{problem}")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
