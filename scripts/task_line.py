"""The one definition of a task line in a Spec Kit tasks.md (standard library only).

A task line starts at column 0 with a `-` or `*` bullet, a checkbox (`[ ]` open, `[x]` or `[X]`
done) and a task ID: `T` and 3 or more digits, as Spec Kit writes them (`T001`). Whitespace or the
end of the line follows the ID; the rest of the line is the task text. Indented lines and lines
without an ID are not task lines. `sync-task-issues.py`, `work_status.py` and
`check_tasks_order.py` all read task lines with `read_task_line`, so they agree on what a task is.
"""

from collections import namedtuple
import re

TASK_LINE_PATTERN = re.compile(r"[-*] \[([ xX])\] (T\d{3,})(?:\s+(.*))?")
TASK_LINE_START = re.compile(r"[-*] \[[ xX]\] T\d")

TaskLine = namedtuple("TaskLine", "task_id done text")
TaskLine.__doc__ = "One task of a tasks.md: its ID (`T001`), whether it is checked, its text."


def read_task_line(line):
    """The TaskLine of one tasks.md line, or None when the line is not a task line. Trailing
    whitespace and the line ending are ignored; the text is everything after the task ID."""
    match = TASK_LINE_PATTERN.fullmatch(line.rstrip())
    if not match:
        return None
    checkbox, task_id, text = match.groups()
    return TaskLine(task_id, checkbox != " ", text or "")


def is_malformed_task_line(line):
    """Whether the line starts like a task line (a bullet, a checkbox, `T` and a digit) but is
    not one, such as `T01` or `T001:`. `check_tasks_order.py` fails on such a line, so CI catches
    it in a changed tasks.md."""
    return bool(TASK_LINE_START.match(line)) and read_task_line(line) is None
