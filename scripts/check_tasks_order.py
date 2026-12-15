#!/usr/bin/env python3
"""Check that, for each user story in a tasks.md, a test task comes before implementation.

    python3 scripts/check_tasks_order.py specs/<feature>/tasks.md ...

Stories are compared within a `## Phase` section. Tasks are grouped by their `[USn]` tag, or,
without a tag, by the Phase they are in when its heading names a "User Story".

The first test or source file a task names is its subject. A task is a test task when its subject
is a test path: `test_*`, `*_test.*`, `*.test.*`, `*_spec.*`, `*.spec.*`, `*Test.*`, `*Tests.*`,
`tests/`, `__tests__/`, `spec/`, `testdata/`, `fixtures/`, `fake_*` or `conftest.py`. It is an
implementation task when its subject is another source file (`.py`, `.js`, `.ts`, `.sh`, ...) and
it does not say "test" outside its paths. Config, docs and tasks naming no file are not
classified.

Exit 1: a group's first certain implementation task comes before its first certain test task
(both IDs are printed), a line starts like a task but is not read as one (`T01`, `T001:`; see
task_line.py), or a file cannot be read. Tasks it cannot classify only print a warning.
"""

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from task_line import is_malformed_task_line, read_task_line  # noqa: E402

STORY_TAG = re.compile(r"\[(US\d+)\]")
STORY_HEADING = re.compile(r"user stor(?:y|ies)", re.IGNORECASE)
PATH = re.compile(r"[\w.@-]+(?:/[\w.@-]+)+/?|[\w-]+\.[A-Za-z]\w*")
TEST_NAME = re.compile(  # case-sensitive: `latest.py` is not a test, `BoardTest.java` is
    r"(^|/)(test_[^/]*|[^/]*_test\.[^/]*|[^/]*\.test\.[^/]*|[^/]*_spec\.[^/]*|[^/]*\.spec\.[^/]*"
    r"|(testdata|fixtures)/.*|fake_[^/]*|conftest\.py|[^/]*Tests?\.\w+)$"
)
TEST_DIRECTORY = re.compile(r"(^|/)(tests?|__tests__|spec)/", re.IGNORECASE)


def is_test_path(path):
    """Whether the path is a test file, a fixture or a test helper."""
    return bool(TEST_NAME.search(path) or TEST_DIRECTORY.search(path))


SOURCE_EXTENSIONS = {
    "py", "js", "mjs", "cjs", "ts", "tsx", "jsx", "sh", "bash", "go", "rs", "rb", "java", "kt",
    "swift", "c", "h", "cpp",
}
SAYS_TEST = re.compile(r"(?<![a-z])tests?(?![a-z])", re.IGNORECASE)


def paths_in(text):
    """Paths named in a task, with or without backticks. A bare name (no `/`) that starts with an
    uppercase letter, such as "Node.js", is a name, not a path (unless it names a test file, such
    as `BoardTest.java`)."""
    found = [match.rstrip(".,:;)") for match in PATH.findall(text)]
    return [p for p in found if "/" in p or not p[0].isupper() or is_test_path(p)]


def is_source(path):
    name = path.rsplit("/", 1)[-1]
    return "." in name and name.rsplit(".", 1)[1] in SOURCE_EXTENSIONS


def classify(text):
    """'test', 'implementation' or None (cannot tell). The first test or source file the task
    names is its subject: a task whose subject is a test file is a test task, with or without the
    word "test". A task whose subject is a source file is implementation, unless it says "test"
    outside its paths (then it is not classified)."""
    subject = next((p for p in paths_in(text) if is_test_path(p) or is_source(p)), None)
    if subject is None:
        return None
    if is_test_path(subject):
        return "test"
    return None if SAYS_TEST.search(PATH.sub(" ", text)) else "implementation"


def read_groups(text):
    """[(label, [(task id, task text)])]: one group per story tag in a Phase, or per Phase
    whose heading names a user story (for tasks without a tag)."""
    groups, order = {}, []
    heading, story_phase, task = "", False, None
    for line in text.split("\n"):
        if line.startswith("## "):
            heading, task = line[3:].strip(), None
            story_phase = bool(re.match(r"Phase\b", heading) and STORY_HEADING.search(heading))
            continue
        parsed = read_task_line(line)
        if parsed:
            task = None
            tag = STORY_TAG.search(parsed.text)
            if tag or story_phase:
                key = (heading, tag.group(1) if tag else None)
                if key not in groups:
                    groups[key] = []
                    order.append(key)
                task = [parsed.task_id, parsed.text]
                groups[key].append(task)
        elif task is not None and line.startswith((" ", "\t")) and line.strip():
            task[1] += " " + line.strip()
        elif not line.strip() or line.startswith("#"):
            task = None
    return [(f"{heading} [{tag}]" if tag else heading, groups[(heading, tag)])
            for heading, tag in order]


def check_file(path):
    """(failures, warnings, number of groups checked) for one tasks.md."""
    text = Path(path).read_text(encoding="utf-8")
    failures = [f"{path}:{number}: not read as a task: {line.strip()!r}. Write `- [ ] T001 text`: "
                "`T` and 3 or more digits, then a space or the end of the line."
                for number, line in enumerate(text.split("\n"), 1) if is_malformed_task_line(line)]
    warnings = []
    groups = read_groups(text)
    for label, tasks in groups:
        first = {}
        for task_id, body in tasks:
            kind = classify(body)
            if kind is None:
                warnings.append(f"{path}: warning: {task_id} not classified as test or "
                                f"implementation ({label})")
            else:
                first.setdefault(kind, task_id)
        if "test" in first and "implementation" in first:
            ids = [task_id for task_id, _ in tasks]
            if ids.index(first["implementation"]) < ids.index(first["test"]):
                failures.append(
                    f"{path}: {label}: implementation task {first['implementation']} comes "
                    f"before test task {first['test']}. Write the test task first."
                )
    return failures, warnings, len(groups)


def main(argv=None):
    code = 0
    for path in sys.argv[1:] if argv is None else argv:
        try:
            failures, warnings, checked = check_file(path)
        except (OSError, UnicodeDecodeError) as error:
            print(f"Could not read {path}: {getattr(error, 'strerror', None) or error}",
                  file=sys.stderr)
            code = 1
            continue
        for line in warnings + failures:
            print(line, file=sys.stderr)
        if failures:
            code = 1
        elif not checked:
            print(f"{path}: no user-story Phase checked.")
        elif warnings:
            print(f"{path}: {checked} user stories checked, {len(warnings)} tasks not classified.")
        else:
            print(f"{path}: test tasks come before implementation tasks.")
    return code


if __name__ == "__main__":
    sys.exit(main())
