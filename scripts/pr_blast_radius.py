"""PR blast radius report: rates a pull request from its diff and posts one comment.

    python3 scripts/pr_blast_radius.py <pr-number> [--apply | --not-rated]

The level (low, normal or high) comes only from the default branch's code and configuration and
from the pull request's changed files and line ranges, read through the GitHub API; no file from
the pull request's head is run or read as configuration. Without an option the comment is printed.
`--apply` writes it (only in GitHub Actions); `--not-rated` marks an existing report "not rated"
(the workflow runs it when the main step fails, is cancelled or times out). The comment is advice
for people and never blocks a merge. Specification: specs/017-pr-blast-radius-report/.

Standard library only.
"""

import json
import os
from pathlib import Path
import re
import sys
import tempfile
from typing import NamedTuple
from urllib.parse import quote

# Last on the path, so the standard library comes first (`python3 -I` does not add this directory).
sys.path.append(str(Path(__file__).resolve().parent))

import blast_radius  # noqa: E402
import display_text  # noqa: E402
import path_globs  # noqa: E402
import pr_conventions  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent

# Past this many changed files the files API lists only the first 3,000, so no page is read.
MAX_LISTED_FILES = 3000
# More ranges than this in one file make the file a whole-file change (it keeps overlap checks bounded).
MAX_RANGES = 50

HUNK_HEADER = re.compile(r"@@ -(\d+)(?:,(\d+))? \+\d+(?:,\d+)? @@")


class ChangedFile(NamedTuple):
    path: str  # the path at the head
    previous_path: str | None  # the path before a rename
    ranges: tuple  # old-side (start, end) line ranges of previous_path or path; () is the whole file
    status: str = "modified"  # the files API's status: added, removed, modified, renamed, ...

    @property
    def paths(self):
        """Every path that counts for a rule: the new one, then the previous one."""
        return (self.path,) if self.previous_path is None else (self.path, self.previous_path)

    @property
    def whole_file(self):
        return not self.ranges


class FileList(NamedTuple):
    files: list  # of ChangedFile
    complete: bool  # False when the API did not list every changed file


def old_side_ranges(patch):
    """The old-side line ranges a unified diff changes, in order.

    A block of changed lines with removed lines is the range of the removed lines. A block of only
    added lines is one line, the old line it follows (line 1 at the top). Context lines are not
    counted.
    """
    ranges = []
    old = 1  # the old line the next context or removed line is
    removed = None  # (first, last) of the removed lines of the current block
    added = False  # the current block has added lines

    def close_block():
        nonlocal removed, added
        if removed:
            ranges.append(removed)
        elif added:
            ranges.append((max(old - 1, 1),) * 2)
        removed, added = None, False

    for line in patch.split("\n"):
        header = HUNK_HEADER.match(line)
        if header:
            close_block()
            # `-0,0` and `-N,0` hunks start after line N: the next old line is N + 1.
            old = int(header.group(1)) + (1 if header.group(2) == "0" else 0)
        elif line.startswith("-"):
            removed = (removed[0] if removed else old, old)
            old += 1
        elif line.startswith("+"):
            added = True
        elif line.startswith("\\"):
            continue  # "\ No newline at end of file"
        else:
            close_block()
            old += 1
    close_block()
    return tuple(ranges)


def changed_file(entry):
    """A `ChangedFile` from one entry of the files API (`filename`, `previous_filename`,
    `status`, `patch`). No patch, or more than `MAX_RANGES` ranges, makes it a whole-file change."""
    names = (entry["filename"], entry.get("previous_filename"))
    if not isinstance(names[0], str) or not isinstance(names[1], (str, type(None))):
        raise TypeError("a file name is not text")
    status = entry.get("status", "modified")
    if status == "copied":  # the source is untouched: no previous path, the whole new file
        return ChangedFile(entry["filename"], None, (), status)
    ranges = old_side_ranges(entry["patch"]) if entry.get("patch") else ()
    if len(ranges) > MAX_RANGES:
        ranges = ()
    return ChangedFile(entry["filename"], entry.get("previous_filename"), ranges, status)


def file_list(entries, changed_files):
    """The files of the API's entries. The list is incomplete when `changed_files` is 3,000 or more
    (the API lists at most 3,000) or fewer entries came back than the pull request has."""
    complete = changed_files < MAX_LISTED_FILES and len(entries) >= changed_files
    return FileList([changed_file(entry) for entry in entries], complete)


# -- the level ----------------------------------------------------------------------------------

LOW, NORMAL, HIGH = "low", "normal", "high"
LEVELS = (LOW, NORMAL, HIGH)  # lowest first
IMPLEMENTATION_PROFILE = "implementation"
# A profile gives its files this level; any other profile gives normal.
PROFILE_LEVELS = {blast_radius.DEFAULT_PROFILE: LOW, blast_radius.ESCALATED_PROFILE: HIGH}

# Files that set the level: a pull request changing one is high, because it could lower the level
# of its own report. The scripts are this script and every script it imports, directly or not; a
# test walks the imports and keeps the list complete. The workflow itself is covered by the globs.
LEVEL_FILES = (
    "project-context.toml",
    "agent-definitions/agents.toml",
    "scripts/pr_blast_radius.py",
    "scripts/blast_radius.py",
    "scripts/check_roadmap_dependencies.py",
    "scripts/display_text.py",
    "scripts/path_globs.py",
    "scripts/pr_conventions.py",
    "scripts/project_context.py",
    "scripts/roadmap_issues.py",
)
# Any workflow can write as `github-actions[bot]` and so rewrite the report comment.
LEVEL_GLOBS = (".github/workflows/**", ".github/actions/**")
# Files those scripts name that do not set the level: data the overlaps read (they can only add
# overlap lines), and files other commands of the same modules read, never this report.
NON_LEVEL_FILES = (
    "ROADMAP.md", "plan.md", "spec.md", "tasks.md",
    ".github/pull_request_template.md", ".specify/extensions.yml",
    ".specify/memory/constitution.md", "AGENTS.md", "CLAUDE.md", "docs/bootstrap.md",
    "docs/rule-map.md",
)
# Statuses of a file that appears under a new path.
NEW_PATH_STATUSES = ("added", "renamed", "copied")
SCRIPT_MODULE = re.compile(r"scripts/([^/]+)\.py")
SCRIPT_ENTRY = re.compile(r"scripts/([^/]+)(/.*)?")
# Names a script can import: the standard library's and this report's own scripts.
SHADOWED_MODULES = frozenset(sys.stdlib_module_names) | {
    match.group(1) for path in LEVEL_FILES if (match := SCRIPT_MODULE.fullmatch(path))}

MAX_NAMES = 5


class Rating(NamedTuple):
    level: str
    profile: str
    reason: str
    in_reach: list | None  # failures in reach; None when the project sets no failure list
    checked: bool = True  # False when the failures were not fully checked


# Only these names are shown: the author chooses file names, and the comment is markdown written
# with a write token, so a backtick, `<`, `@`, `#` or `[` must never reach it.
SAFE_NAME = re.compile(r"[A-Za-z0-9._/+-]+")
NAME_NOT_SHOWN = "a file whose name cannot be shown"


def shown_path(path):
    """A path as written in the comment: in backticks when its name is safe, else a fixed phrase."""
    return f"`{path}`" if SAFE_NAME.fullmatch(path) else NAME_NOT_SHOWN


def names_text(paths):
    """At most five distinct paths as written in the comment, then how many more there are."""
    paths = list(dict.fromkeys(paths))
    shown = ", ".join(shown_path(path) for path in paths[:MAX_NAMES])
    return shown if len(paths) <= MAX_NAMES else f"{shown} and {len(paths) - MAX_NAMES} more"


def shadows_module(path):
    """True when `path` under `scripts/` could be imported in place of a module a script imports.

    Any entry directly under `scripts/` other than a plain `.py` file counts (a package, bytecode,
    an extension module, a symlink), and so does anything under `__pycache__` or a directory; the
    name is what comes before the first `.`.
    """
    entry = SCRIPT_ENTRY.fullmatch(path)
    if not entry:
        return False
    first, nested = entry.group(1), entry.group(2)
    if first == "__pycache__":
        return True
    if not nested and first.endswith(".py"):
        return False  # a plain `scripts/<name>.py`: only a new one shadows, see below
    return first.split(".", 1)[0] in SHADOWED_MODULES


def is_level_setting(changed, path):
    if (path in LEVEL_FILES or any(path_globs.matches(glob, path) for glob in LEVEL_GLOBS)
            or shadows_module(path)):
        return True
    # A new `scripts/<name>.py` named like a standard module shadows it for every script.
    shadow = SCRIPT_MODULE.fullmatch(path)
    return bool(shadow and path == changed.path and changed.status in NEW_PATH_STATUSES
                and shadow.group(1) in sys.stdlib_module_names)


def route_of(config, changed):
    """(level, route, profile, path) of the best route for a file: the highest level, then the first
    route in the file, then the first path. A file in no route is normal."""
    best = None  # (-level index, route index, level index, route, profile, path)
    for path in changed.paths:
        for index, (route, profile) in enumerate(config.routes.items()):
            if any(path_globs.matches(pattern, path) for pattern in config.route_paths.get(route, ())):
                level_index = LEVELS.index(PROFILE_LEVELS.get(profile, NORMAL))
                found = (-level_index, index, level_index, route, profile, path)
                if best is None or found[:2] < best[:2]:
                    best = found
    if best is None:
        return NORMAL, None, None, changed.path
    return LEVELS[best[2]], best[3], best[4], best[5]


def rate(files, complete, config, config_error=False, budget_low=False):
    """The level, profile and reason of a pull request; the first rule that applies wins.

    1. The file list is incomplete or the API budget is low; 2. the configuration could not be
    read; 3. a changed path sets the level; 4. a changed path is in reach of an irreversible
    failure; 5. the routes: each file takes its route's profile's level, the pull request the
    highest, and the first file at that level decides.
    """
    config = config or blast_radius.BlastConfig({}, [])
    paths = [path for changed in files for path in changed.paths]
    reach = None
    if not config_error and config.failures:
        reach = blast_radius.failures_in_reach(config, [blast_radius.Citation(p) for p in paths], ())

    def high(reason, checked=True):
        return Rating(HIGH, blast_radius.ESCALATED_PROFILE, reason, reach, checked)

    if budget_low:
        return high("High: the API budget is low, so the files were not read.", checked=False)
    if not complete:
        return high("High: GitHub did not list every changed file, so the whole change counts.",
                    checked=False)
    if config_error:
        return high("High: the risk configuration in project-context.toml could not be read.",
                    checked=False)
    setting = [path for changed in files for path in changed.paths if is_level_setting(changed, path)]
    if setting:
        return high(f"High: it changes files that set the level: {names_text(setting)}.")
    if reach:
        in_reach = [path for path in paths
                    if any(path_globs.matches(pattern, path)
                           for failure in reach for pattern in failure.paths)]
        return high(f"High: it changes {names_text(in_reach)}, in reach of "
                    f"{' and '.join(failure.name for failure in reach)}.")
    if not files:
        return Rating(LOW, blast_radius.DEFAULT_PROFILE, "Low: the pull request changes no files.",
                      reach)
    level, route, profile, path = max(
        (route_of(config, changed) for changed in files),
        key=lambda found: LEVELS.index(found[0]))
    if level == HIGH:
        profile = blast_radius.ESCALATED_PROFILE
    place = f"the {route} route" if route else "no route"
    return Rating(level, profile or IMPLEMENTATION_PROFILE,
                  f"{level.capitalize()}: {shown_path(path)} is in {place}.", reach)


# -- the comment --------------------------------------------------------------------------------

REPORT_MARKER = re.compile(
    r"<!-- pr-blast-radius: level=(low|normal|high|none) profile=([a-z0-9-]+|none) "
    r"rules=[0-9a-f]{40} head=[0-9a-f]{40} -->")
MARKER_PROFILE = re.compile(r"[a-z0-9-]+")
HEADING = "## Blast radius:"
DOOR_NOTE = "The pull request says two-way; this change is rated high."


SERVER_URL = re.compile(r"https://[A-Za-z0-9.-]+")
RUN_REPOSITORY = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*/[A-Za-z0-9][A-Za-z0-9._-]*")
RUN_ID = re.compile(r"[0-9]+")


def run_url(environ=None):
    """The link to this workflow run, or None unless the server, repository and run id variables
    are all set and well formed."""
    environ = os.environ if environ is None else environ
    server = environ.get("GITHUB_SERVER_URL", "")
    repository = environ.get("GITHUB_REPOSITORY", "")
    run_id = environ.get("GITHUB_RUN_ID", "")
    if (SERVER_URL.fullmatch(server) and RUN_REPOSITORY.fullmatch(repository)
            and RUN_ID.fullmatch(run_id)):
        return f"{server}/{repository}/actions/runs/{run_id}"
    return None


def marker_line(level, profile, rules, head):
    """The hidden last line: a hint for people and tools, never proof of the level."""
    profile = profile if MARKER_PROFILE.fullmatch(profile) else "none"
    return f"<!-- pr-blast-radius: level={level} profile={profile} rules={rules} head={head} -->"


def door_mismatch(body, level):
    """True when the pull request body's first visible `Door:` line says two-way and the level is
    high. The declared door never sets the level."""
    if level != HIGH:
        return False
    for line in pr_conventions.visible_pr_body_lines(body or ""):
        found = pr_conventions.MERGE_DANGER_DOOR_LINE.match(line)
        if found:
            return found.group(1).lower() == "two-way"
    return False


def failure_lines(rating):
    in_reach = rating.in_reach
    if not rating.checked:
        return ["- Irreversible failures: not checked"]
    if in_reach is None:
        return ["- Irreversible failures: none configured"]
    if not in_reach:
        return ["- Irreversible failures: none in reach"]
    return ["- Irreversible failures:"] + [f"  - {failure.name} \u2014 {failure.outcome}"
                                           for failure in in_reach]


def render_report(rating, head, rules, door_note=False, overlaps=None, run_url=None):
    """The rated comment; `head` and `rules` are 40-character commit ids. `overlaps` is an
    `OverlapReport`; without one the comment has no Overlaps and Compared lines. `run_url`, when
    given, links the workflow run in the footer."""
    lines = [f"{HEADING} {rating.level}", "", rating.reason, "",
             *failure_lines(rating), f"- Review profile: {rating.profile}",
             *overlap_report_lines(overlaps), ""]
    if door_note:
        lines += [DOOR_NOTE, ""]
    run = f" in [this run]({run_url})" if run_url else ""
    lines += [f"Rated {head[:7]} with the rules at {rules[:7]}{run}. The level is worked out by CI "
              "from the diff; it never blocks the merge.", "",
              marker_line(rating.level, rating.profile, rules, head)]
    return "\n".join(lines)


def render_not_rated(head, rules, run_url=None):
    """The comment of a run that failed, was cancelled or timed out; it replaces the whole body."""
    run = f"[the workflow run]({run_url})" if run_url else "the workflow run"
    return "\n".join([
        f"{HEADING} not rated", "",
        f"The latest run could not rate {head[:7]}; see {run}. The next push rates it "
        "again.", "",
        marker_line("none", "none", rules, head)])


# -- reading the pull request -------------------------------------------------------------------

# Below this many remaining requests of the `core` quota no more file page is read.
BUDGET_RESERVE = 100
FILES_PER_PAGE = 100
COMMENTS_PER_PAGE = 100
MAX_COMMENT_PAGES = 10
COMMIT_ID = re.compile(r"[0-9a-f]{40}")


class PullRequest(NamedTuple):
    head: str  # the head commit id
    changed_files: int
    body: str
    comments: int  # the number of issue comments
    head_ref: str | None = None  # the branch name; chosen freely by the author of a fork
    head_repo: str | None = None  # the head repository's full name; None when it was deleted
    base_ref: str | None = None  # the branch the pull request targets


def read_json(what, *args):
    """The JSON a `gh api` read answers; `ReadError` names `what` and never repeats the answer."""
    text = blast_radius.gh_read(what, *args)
    try:
        return json.loads(text)
    except ValueError:
        raise blast_radius.ReadError(f"could not read {what}: the answer is not JSON") from None


def read_remaining(*resources):
    """Remaining requests of the quota (`core` by default); the lowest of several (`core`,
    `graphql`) when named. Asking costs nothing."""
    answer = read_json("the API quota", "api", "rate_limit")
    found = []
    for resource in resources or ("core",):
        try:
            remaining = answer["resources"][resource]["remaining"]
        except (KeyError, TypeError):
            remaining = None
        if not isinstance(remaining, int) or isinstance(remaining, bool):
            raise blast_radius.ReadError("could not read the API quota: unexpected answer")
        found.append(remaining)
    return min(found)


def is_count(value):
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def read_pull_request(api, number):
    answer = read_json("the pull request", "api", f"{api}/pulls/{number}")
    try:
        head, changed_files, body = answer["head"]["sha"], answer["changed_files"], answer["body"]
        comments = answer["comments"]
    except (KeyError, TypeError):
        head = None
    if (not isinstance(head, str) or not COMMIT_ID.fullmatch(head)
            or not is_count(changed_files) or not isinstance(body, (str, type(None)))
            or not is_count(comments)):
        raise blast_radius.ReadError("could not read the pull request: unexpected answer")
    return PullRequest(head, changed_files, body or "", comments, *branch_names(answer))


def text_or_none(value):
    return value if isinstance(value, str) else None


def branch_names(answer):
    """(head branch, head repository, base branch) of a pull request answer; None for any that is
    missing. They only decide what the overlaps leave out and where the other pull requests are
    listed, and never reach the comment."""
    head, base = answer.get("head"), answer.get("base")
    head = head if isinstance(head, dict) else {}
    repo = head.get("repo") if isinstance(head.get("repo"), dict) else {}
    return (text_or_none(head.get("ref")), text_or_none(repo.get("full_name")),
            text_or_none(base.get("ref")) if isinstance(base, dict) else None)


def read_files(api, number, changed_files, remaining):
    """The pull request's files and whether the quota stopped the reading.

    `remaining` is the quota read just before; it is read again before every page after the first.
    A pull request with 3,000 or more files reads no page (the API lists at most 3,000).
    """
    entries, budget_low = [], False
    if changed_files < MAX_LISTED_FILES:
        page = 1
        while len(entries) < changed_files:
            if page > 1:
                remaining = read_remaining()
            if remaining < BUDGET_RESERVE:
                budget_low = True
                break
            batch = read_json("the changed files", "api",
                              f"{api}/pulls/{number}/files?per_page={FILES_PER_PAGE}&page={page}")
            if not isinstance(batch, list):
                raise blast_radius.ReadError("could not read the changed files: unexpected answer")
            entries += batch
            if len(batch) < FILES_PER_PAGE:
                break
            page += 1
    try:
        return file_list(entries, changed_files), budget_low
    except (KeyError, TypeError, AttributeError):
        raise blast_radius.ReadError("could not read the changed files: unexpected answer") from None


# -- the overlaps -------------------------------------------------------------------------------

# Below this many remaining requests the overlaps are skipped: `core` before the other pull requests
# and issues are read, `graphql` before the features' linked branches are.
OVERLAP_RESERVE = 300
OTHER_PULL_REQUESTS = 30
PULL_REQUEST_PAGE = OTHER_PULL_REQUESTS + 1  # one more shows whether older ones exist
FILES_PAGE = 100  # a pull request whose one page of files is full has 100 or more files
MAX_ISSUE_PAGES = 10
MAX_OVERLAP_LINES = 20

NOT_CHECKED = "Overlaps not checked: "
UNREADABLE = f"{NOT_CHECKED}GitHub could not be read."
BUDGET_LOW = f"{NOT_CHECKED}the API budget is low."
TOO_MANY_ISSUES = f"{NOT_CHECKED}too many open issues."
NO_OVERLAP = "none"
OLDER_MAY_EXIST = "older open pull requests may not be compared"


class BudgetLow(Exception):
    """The API quota is below the reserve the overlaps need."""


class PrCounts(NamedTuple):
    pull_requests: int  # compared
    typed_issues: int
    features: int
    without_files: int  # compared items that name no file
    not_compared: int  # pull requests with 100 or more files
    skipped_untrusted: int  # issues from outside contributors
    older_may_exist: bool  # the page of other pull requests was full


class OverlapReport(NamedTuple):
    lines: list | None  # the overlap lines; None when the overlaps were not checked
    counts: PrCounts | None
    note: str | None  # the fixed "Overlaps not checked" phrase when `lines` is None


NO_COUNTS = PrCounts(0, 0, 0, 0, 0, 0, False)


def not_checked(phrase):
    return OverlapReport(None, None, phrase)


def citations_of(files):
    """Old-side citations of changed files: the previous path of a rename (not of a copy, whose
    source stays), a whole file when no ranges are known."""
    found = []
    for changed in files:
        path = changed.previous_path if changed.status == "renamed" else changed.path
        found += ([blast_radius.Citation(path, start, end) for start, end in changed.ranges]
                  or [blast_radius.Citation(path)])
    return found


def pull_request_number(entry):
    number = entry.get("number") if isinstance(entry, dict) else None
    if not is_count(number) or number == 0:
        raise blast_radius.ReadError("could not read the open pull requests: unexpected answer")
    return number


def read_other_pull_requests(api, base_ref, own_number):
    """(items, not compared, older may exist): the other open pull requests as work items.

    One page of 31 is listed, this pull request is left out and at most 30 are kept; each is read
    through one page of its files, and one with a full page is skipped and counted.
    """
    if not isinstance(base_ref, str) or not base_ref:
        raise blast_radius.ReadError("could not read the open pull requests: no base branch")
    # The workflow runs only when the base is the default branch, so this lists that branch's pulls.
    listing = read_json(
        "the open pull requests", "api",
        f"{api}/pulls?state=open&base={quote(base_ref, safe='')}&sort=updated&direction=desc"
        f"&per_page={PULL_REQUEST_PAGE}&page=1")
    if not isinstance(listing, list):
        raise blast_radius.ReadError("could not read the open pull requests: unexpected answer")
    numbers = [pull_request_number(entry) for entry in listing]
    kept = [number for number in numbers if number != own_number][:OTHER_PULL_REQUESTS]
    items, not_compared = [], 0
    for number in kept:
        entries = read_json("the files of a pull request", "api",
                            f"{api}/pulls/{number}/files?per_page={FILES_PAGE}&page=1")
        if not isinstance(entries, list):
            raise blast_radius.ReadError("could not read the files of a pull request: "
                                         "unexpected answer")
        if len(entries) >= FILES_PAGE:
            not_compared += 1
            continue
        try:
            files = [changed_file(item) for item in entries]
        except (KeyError, TypeError, AttributeError):
            raise blast_radius.ReadError(
                "could not read the files of a pull request: unexpected answer") from None
        items.append(blast_radius.WorkItem(f"{blast_radius.PULL_REQUEST_ID}{number}", "pull-request",
                                           citations_of(files), "files of the pull request"))
    items.sort(key=lambda item: blast_radius.item_sort_key(item.id))
    return items, not_compared, len(listing) >= PULL_REQUEST_PAGE


def own_work(pull, api):
    """(issue number, whether it is a Phase issue) of the branch of a pull request from this
    repository, else (None, False). A fork chooses its branch name freely, so it leaves out nothing."""
    if not pull.head_ref or not pull.head_repo or pull.head_repo != api.removeprefix("repos/"):
        return None, False
    try:
        branch = pr_conventions.parse_branch(pull.head_ref)
    except pr_conventions.ConventionError:
        return None, False
    if branch.branch_type == "issue":
        return branch.issue_number, False
    if branch.branch_type == "phase":
        return branch.issue_number, True
    return None, False


def without_own_work(items, issue_number, is_phase):
    """The items without this pull request's own issue and, for a Phase branch, its feature."""
    if issue_number is None:
        return items
    if is_phase:
        return [item for item in items if issue_number not in item.issues]
    return [item for item in items if item.id != f"#{issue_number}"]


def overlap_name(path, cls):
    """The text after the class label that names the path; an unsafe name is never shown."""
    if SAFE_NAME.fullmatch(path):
        return blast_radius.path_phrase(path, cls)
    if cls == blast_radius.SAME_FILE:
        return ", one whose name cannot be shown"
    return f" in {NAME_NOT_SHOWN}"


def describe_overlaps(me, others):
    found = [overlap for other in others if (overlap := blast_radius.tightest_overlap(me, other))]
    return [blast_radius.overlap_line(overlap, me.id, overlap_name)
            for overlap in blast_radius.sorted_overlaps(found)]


def read_overlaps(api, root, number, pull, files):
    """The overlaps of this pull request with the other open work, or why they were not checked.

    Raises `BudgetLow` and `blast_radius.ReadError` for the failures `check_overlaps` words.
    """
    if read_remaining() < OVERLAP_RESERVE:
        raise BudgetLow()
    others, not_compared, older = read_other_pull_requests(api, pull.base_ref, number)

    def check_budget_before_features():
        # The other reads cost about 60 requests, and each feature reads linked branches (graphql).
        if read_remaining("core", "graphql") < OVERLAP_RESERVE:
            raise BudgetLow()

    work, counts = blast_radius.read_items(api, root, max_pages=MAX_ISSUE_PAGES,
                                           before_features=check_budget_before_features)
    work = without_own_work(work, *own_work(pull, api))
    compared = others + work
    me = blast_radius.WorkItem(f"{blast_radius.PULL_REQUEST_ID}{number}", "pull-request",
                               citations_of(files), "files of the pull request")
    totals = PrCounts(
        len(others), sum(1 for item in work if item.kind == "typed-issue"),
        sum(1 for item in work if item.kind == "feature"),
        sum(1 for item in compared if not item.citations), not_compared,
        counts.skipped_untrusted, older)
    lines = describe_overlaps(me, compared)
    return OverlapReport(lines, totals, None)


def check_overlaps(api, root, number, pull, files, budget_low):
    """`read_overlaps`, with every failure turned into its fixed phrase; the level never depends
    on it, and no text from GitHub's answers is put in the comment (the details go to the log)."""
    if budget_low:
        return not_checked(BUDGET_LOW)
    if not files.complete:
        return not_checked(UNREADABLE)  # a part of the changed files is unknown: nothing to compare
    if not files.files:
        return OverlapReport([], NO_COUNTS, None)  # nothing to compare, so nothing to read
    try:
        return read_overlaps(api, root, number, pull, files.files)
    except BudgetLow:
        return not_checked(BUDGET_LOW)
    except blast_radius.TooManyPagesError as error:
        print(blast_radius.error_text(f"Note: {error}"), file=sys.stderr)
        return not_checked(TOO_MANY_ISSUES)
    except Exception as error:  # nothing about the overlaps may change the level or end the run
        print(blast_radius.error_text(f"Note: the overlaps were not checked: {error}"),
              file=sys.stderr)
        return not_checked(UNREADABLE)


def overlaps_text(overlaps):
    """The Overlaps line of the comment."""
    if overlaps.lines is None:
        return f"- Overlaps: {overlaps.note}"
    if overlaps.lines:
        shown_lines = overlaps.lines[:MAX_OVERLAP_LINES]
        more = len(overlaps.lines) - len(shown_lines)
        text = "; ".join(shown_lines) + (f"; and {more} more" if more else "")
        return f"- Overlaps: {text}"
    return f"- Overlaps: {NO_OVERLAP}"


def plural(count, noun):
    """`1 issue`, `2 issues`: the noun in the singular only for a count of one."""
    return f"{count} {noun}" + ("" if count == 1 else "s")


def compared_text(counts):
    older = f"; {OLDER_MAY_EXIST}" if counts.older_may_exist else ""
    one = counts.without_files == 1
    return (f"- Compared: {plural(counts.pull_requests, 'pull request')}, "
            f"{plural(counts.typed_issues, 'issue')} and {plural(counts.features, 'feature')} "
            f"in progress ({counts.without_files} {'names' if one else 'name'} no files; "
            f"{plural(counts.not_compared, 'pull request')} not compared{older}; "
            f"skipped {counts.skipped_untrusted} from outside contributors)")


def overlap_report_lines(overlaps):
    """The Overlaps and Compared lines; none in a report made without overlaps."""
    if overlaps is None:
        return []
    found = [overlaps_text(overlaps)]
    if overlaps.counts:
        found.append(compared_text(overlaps.counts))
    return found


# -- the report comment -------------------------------------------------------------------------

REPORT_AUTHOR = "github-actions[bot]"
MARKER_HEAD = re.compile(r" head=([0-9a-f]{40}) -->")


class ReportComment(NamedTuple):
    id: int
    body: str


def last_line(body):
    return body.replace("\r\n", "\n").rstrip("\n").split("\n")[-1]


def as_report(comment):
    """The comment as a `ReportComment` when it is the report, else None.

    It is the report only when its author is `github-actions[bot]`, its body starts with
    `## Blast radius:` and its last line is the marker. Anyone with write access can still write as
    that author, so the marker is a hint for people, never proof of the level.
    """
    if not isinstance(comment, dict):
        return None
    body, user = comment.get("body"), comment.get("user")
    if (isinstance(body, str) and isinstance(user, dict) and user.get("login") == REPORT_AUTHOR
            and isinstance(comment.get("id"), int) and body.startswith(HEADING)
            and REPORT_MARKER.fullmatch(last_line(body))):
        return ReportComment(comment["id"], body)
    return None


def marker_head(body):
    return MARKER_HEAD.search(last_line(body)).group(1)


def read_comment_page(api, number, page):
    comments = read_json(
        "the comments", "api",
        f"{api}/issues/{number}/comments?per_page={COMMENTS_PER_PAGE}&page={page}")
    if not isinstance(comments, list):
        raise blast_radius.ReadError("could not read the comments: unexpected answer")
    return comments


def comment_pages(count):
    """The comment pages to read, in order: page 1, then the last pages backwards, ten at most."""
    last = max(-(-count // COMMENTS_PER_PAGE), 1)
    return [1] + list(range(last, max(last - (MAX_COMMENT_PAGES - 1), 1), -1))


def find_reports(api, number, comment_count):
    """The report comments, newest first. Page 1 (where the first report usually is) and the last
    pages backwards are read, ten pages at most, so comments added after the report cannot push it
    out of reach. `comment_count` is the pull request's `comments`."""
    reports = []
    for page in comment_pages(comment_count):
        comments = read_comment_page(api, number, page)
        reports += [report for report in map(as_report, comments) if report]
    return sorted(reports, key=lambda found: found.id, reverse=True)


def send_comment(method, path, body):
    """Create (POST) or change (PATCH) a comment; `-F body=@file` sends the text as a string."""
    handle = tempfile.NamedTemporaryFile("wb", suffix=".md", delete=False)
    try:
        with handle:
            handle.write(body.encode("utf-8"))
        result = blast_radius.gh("api", "-X", method, path, "-F", f"body=@{handle.name}",
                                 check=False)
    finally:
        Path(handle.name).unlink(missing_ok=True)
    if result.returncode != 0:
        raise blast_radius.WriteError(f"could not write the report comment: {result.stderr.strip()}")


def delete_comment(api, comment_id):
    result = blast_radius.gh("api", "-X", "DELETE", f"{api}/issues/comments/{comment_id}",
                             check=False)
    if result.returncode != 0:
        raise blast_radius.WriteError(
            f"could not delete an old report comment: {result.stderr.strip()}")


def publish(api, number, newest, text):
    """Write the report: update the newest one in place (`newest`, a `ReportComment` or None) or
    create one. Nothing is written when the newest report already has this text."""
    if newest is None:
        send_comment("POST", f"{api}/issues/{number}/comments", text)
    elif newest.body != text:
        send_comment("PATCH", f"{api}/issues/comments/{newest.id}", text)


# -- the command --------------------------------------------------------------------------------

POSITIVE_INTEGER = re.compile(r"[0-9]{1,9}")
REPOSITORY_NAME = re.compile(r"[A-Za-z0-9._-]+/[A-Za-z0-9._-]+")
CHANGED_MESSAGE = "The pull request changed while it was rated; the next run rates it."


def build_parser():
    parser = blast_radius.Parser(
        prog="pr_blast_radius.py",
        description="Rate a pull request from its diff and print or post the blast radius comment.")
    parser.add_argument("pr_number", metavar="PR_NUMBER", help="the pull request number")
    which = parser.add_mutually_exclusive_group()
    which.add_argument("--apply", action="store_true",
                       help="write the comment (only in GitHub Actions)")
    which.add_argument("--not-rated", action="store_true",
                       help="mark the existing report not rated (only in GitHub Actions)")
    return parser


def parse_arguments(argv):
    args = build_parser().parse_args(argv)
    if not POSITIVE_INTEGER.fullmatch(args.pr_number) or int(args.pr_number) == 0:
        raise blast_radius.UsageError(
            f"{display_text.quoted(args.pr_number)} is not a positive pull request number")
    args.number = int(args.pr_number)
    if (args.apply or args.not_rated) and os.environ.get("GITHUB_ACTIONS") != "true":
        raise blast_radius.UsageError(
            "only CI writes the report: --apply and --not-rated run only in GitHub Actions")
    return args


def repository_api():
    name = os.environ.get("GITHUB_REPOSITORY")
    if not name:
        return blast_radius.repository_api()
    if not REPOSITORY_NAME.fullmatch(name):
        raise blast_radius.UsageError("GITHUB_REPOSITORY is not of the form owner/name")
    return f"repos/{name}"


def rules_commit(root):
    """The commit of the checkout whose code and configuration rate the pull request."""
    done = blast_radius.run("git", "rev-parse", "HEAD", cwd=root)
    commit = done.stdout.strip()
    if done.returncode != 0 or not COMMIT_ID.fullmatch(commit):
        raise blast_radius.ReadError("could not read the rules commit (git rev-parse HEAD)")
    return commit


def load_config(root):
    """(configuration, whether it could not be read); the reason goes to the log only."""
    try:
        return blast_radius.load_blast_config(root), False
    except blast_radius.UsageError as error:
        print(blast_radius.error_text(f"Note: {error}"), file=sys.stderr)
        return None, True


def mark_not_rated(api, number, rules):
    """`--not-rated`: replace the report with the "not rated" form unless it rates this head."""
    pull = read_pull_request(api, number)
    reports = find_reports(api, number, pull.comments)
    if not reports:
        print("No report comment to mark.")
    elif marker_head(reports[0].body) == pull.head:
        print("The report already rates the current head.")
    else:
        send_comment("PATCH", f"{api}/issues/comments/{reports[0].id}",
                     render_not_rated(pull.head, rules, run_url()))
        print("Marked the report not rated.")
    return 0


def report(args, api, root, rules):
    """Rate the pull request and print or write the comment."""
    remaining = read_remaining()
    first = read_pull_request(api, args.number)
    files, budget_low = read_files(api, args.number, first.changed_files, remaining)
    config, config_error = load_config(root)
    rating = rate(files.files, files.complete, config, config_error, budget_low)
    overlaps = check_overlaps(api, root, args.number, first, files, budget_low)
    second = read_pull_request(api, args.number)
    if second.head != first.head:
        print(CHANGED_MESSAGE)
        return 0
    text = render_report(rating, first.head, rules, door_mismatch(first.body, rating.level),
                         overlaps, run_url() if args.apply else None)
    if not args.apply:
        print(text)
        return 0
    reports = find_reports(api, args.number, second.comments)
    try:
        publish(api, args.number, reports[0] if reports else None, text)
    except blast_radius.WriteError:
        if reports:  # best effort: the run failed, so the report must not claim to rate this head
            try:
                send_comment("PATCH", f"{api}/issues/comments/{reports[0].id}",
                             render_not_rated(first.head, rules, run_url()))
            except blast_radius.WriteError:
                pass
        raise
    for old in reports[1:]:
        delete_comment(api, old.id)
    print(display_text.printable(
        f"level={rating.level} profile={rating.profile} head={first.head}"))
    return 0


def main(argv=None, root=ROOT):
    try:
        args = parse_arguments(argv)
        api = repository_api()
        rules = rules_commit(root)
        if args.not_rated:
            return mark_not_rated(api, args.number, rules)
        return report(args, api, root, rules)
    except blast_radius.UsageError as error:
        print(blast_radius.error_text(f"Error: {error}"), file=sys.stderr)
        return 1
    except (blast_radius.ReadError, blast_radius.WriteError) as error:
        print(blast_radius.error_text(f"Error: {error}"), file=sys.stderr)
        return 2
    except SystemExit:
        raise
    except BaseException as error:  # never show a traceback; KeyboardInterrupt counts too
        detail = str(error) or type(error).__name__
        print(blast_radius.error_text(f"Error: something went wrong: {detail}"), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
