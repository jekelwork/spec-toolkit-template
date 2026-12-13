"""Blast radius report: finds work in flight that touches the same files as a piece of work.

The functions here are the collision core behind four commands:

- `collisions`: the overlaps between the open issues and features in progress, or those of one item
  or of a draft text not yet posted.
- `issue-block`: the Blast radius block of a typed issue, printed or, with `--apply`, written to it.
- `recheck`: the overlaps of one item as warnings, read from the working tree or the issue; it never
  blocks.
- `plan-section`: the Blast radius section of a feature's `plan.md`, printed or, with `--apply`,
  written to it.

Standard library only.
"""

import argparse
import base64
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from types import MappingProxyType
from typing import NamedTuple
from urllib.parse import quote

import display_text
import path_globs
import project_context
import roadmap_issues

ROOT = Path(__file__).resolve().parent.parent

# Pair classification: lines between two citations, and the widest range that still
# counts as lines. A wider range is a whole-file citation.
SAME_AREA_GAP = 60
WHOLE_FILE_RANGE = 40


class ReadError(Exception):
    """Something could not be read; the report must not say "No overlap"."""


class WriteError(Exception):
    """Something could not be written to GitHub."""


def error_text(message):
    """An error message as one escaped line, safe to print (the values in it are not trusted)."""
    return display_text.error_text(message, single_line=True)


def run(*command, cwd=ROOT, errors="strict"):
    """Run a command and return the result without raising. The one place git is called."""
    return subprocess.run(command, cwd=cwd, capture_output=True, encoding="utf-8", errors=errors,
                          stdin=subprocess.DEVNULL, check=False)


def gh(*args, check=True):
    """Run `gh`. Tests replace this with the fake in `fake_github.py`."""
    result = run("gh", *args)
    if check and result.returncode != 0:
        raise ReadError(result.stderr.strip())
    return result


# -- citations ----------------------------------------------------------------------------------


class Citation(NamedTuple):
    path: str
    start: int | None = None  # both None: the whole file
    end: int | None = None


# A line suffix has at most 9 digits; a longer number is not read as a line number.
TOKEN = re.compile(r"[\w./-]+(?::(\d{1,9})(?:-(\d{1,9}))?(?!\d|-\d))?")


def tracked_files(root=ROOT):
    # -z keeps a non-ASCII path as it is, not as an escaped, quoted string. A path that is not
    # UTF-8 gets replacement characters ("replace", not "surrogateescape"): paths are printed in
    # reports, and a lone surrogate would crash the printing.
    result = run("git", "ls-files", "-z", cwd=root, errors="replace")
    if result.returncode != 0:
        raise ReadError(f"git ls-files failed: {result.stderr.strip()}")
    # A path with an unsafe character is dropped: no citation may resolve to a path that would be
    # printed, or written into an issue body or plan.md, as it is.
    return [path for path in result.stdout.split("\0")
            if path and not display_text.has_unsafe(path)]


def resolve_path(token, tracked, basenames):
    """The tracked file a token names: a path from the root (with a `/` or a leading `./`), or a
    bare name only one tracked file has."""
    if token.startswith("./"):
        token = token[2:]
        return token if token in tracked else None
    if "/" in token:
        return token if token in tracked else None
    if len(basenames.get(token, ())) == 1:
        return basenames[token][0]
    return None


def extract_citations(text, tracked):
    """Citations of tracked files in `text`, in order of first appearance, each once."""
    known = set(tracked)
    basenames = {}
    for path in tracked:
        basenames.setdefault(path.rsplit("/", 1)[-1], []).append(path)
    found = {}  # a dict keeps the order and makes the duplicate check fast
    for match in TOKEN.finditer(text):
        first, last = match.group(1), match.group(2)
        token = match.group(0)
        if first is not None:
            token = token[:token.index(":")]
        path = resolve_path(token.rstrip("."), known, basenames)
        if path is None:
            continue
        citation = Citation(path)
        if first is not None:
            start, end = sorted((int(first), int(last or first)))
            if end - start + 1 <= WHOLE_FILE_RANGE:
                citation = Citation(path, start, end)
        found[citation] = None
    return list(found)


def blast_radius_files_line(text):
    """The `Files:` bullet (with its indented continuation lines) of a `## Blast radius` section.

    The section is the last one, bounded as in research R8 (`block_bounds`). Without such a pair
    the last `## Blast radius` heading outside code fences starts it and the next `## ` heading
    ends it. Returns None when the text has no such section, and "" when the section has no
    `Files:` line.
    """
    lines = text.split("\n")
    bounds = block_bounds(lines)
    if bounds:
        start, stop = bounds
    else:
        fenced = fenced_lines(lines)
        starts = [i for i, line in enumerate(lines)
                  if not fenced[i] and HEADING.fullmatch(line.rstrip("\r"))]
        if not starts:
            return None
        start, stop = starts[-1], len(lines)
    collected = []
    for line in (line.rstrip("\r") for line in lines[start + 1:stop]):
        if re.match(r" {0,3}## ", line):
            break
        if collected and line.startswith((" ", "\t")) and line.strip():
            collected.append(line)
        elif re.match(r"\s*[-*]?\s*\**Files:", line):
            collected = [line]
        elif collected:
            break
    return "\n".join(collected)


def plan_citations(text, tracked):
    """Citations of a `plan.md`: only the Blast radius `Files:` line when the section exists."""
    files_line = blast_radius_files_line(text)
    return extract_citations(text if files_line is None else files_line, tracked)


# -- overlaps -----------------------------------------------------------------------------------

SAME_LINES, SAME_AREA, SAME_FILE = "same-lines", "same-area", "same-file"
CLASSES = (SAME_LINES, SAME_AREA, SAME_FILE)  # tightest first


class WorkItem(NamedTuple):
    id: str  # "#12", a feature directory, or the `--as` value of a draft
    kind: str  # "typed-issue", "feature" or "draft"
    citations: list
    source: str  # where it was read, for the report
    issues: tuple = ()  # the Phase issue numbers of a feature; empty for other kinds


class Overlap(NamedTuple):
    items: tuple  # the two item ids
    cls: str
    path: str
    evidence: tuple  # the two citations that gave the class


def classify_citations(a, b):
    """The class two citations of the same file give."""
    if a.start is None or b.start is None:
        return SAME_FILE
    gap = max(a.start, b.start) - min(a.end, b.end) - 1  # lines between the two ranges
    if gap < 0:
        return SAME_LINES
    return SAME_AREA if gap <= SAME_AREA_GAP else SAME_FILE


def tightest_overlap(first, second):
    """The tightest overlap between two items, or None."""
    by_path = {}
    for b in second.citations:
        by_path.setdefault(b.path, []).append(b)  # only same-path pairs can overlap
    best = None
    for a in first.citations:
        for b in by_path.get(a.path, ()):
            cls = classify_citations(a, b)
            if best is None or CLASSES.index(cls) < CLASSES.index(best.cls):
                best = Overlap((first.id, second.id), cls, a.path, (a, b))
                if cls == SAME_LINES:
                    return best  # no later pair is tighter, and the first of equals wins
    return best


def find_overlaps(items):
    """One overlap per pair of items that share a file, in input order."""
    overlaps = []
    for index, first in enumerate(items):
        for second in items[index + 1:]:
            if first.id == second.id:
                continue
            overlap = tightest_overlap(first, second)
            if overlap:
                overlaps.append(overlap)
    return overlaps


# -- reading work items -------------------------------------------------------------------------

TYPED_PREFIXES = ("CHORE:", "CI:", "DOCS:", "FIX:", "REFACTOR:", "TEST:")
ISSUE_FIELDS = (
    "{number, title, body, author: .user.login, author_association, "
    "labels: [.labels[]?.name]}"
)
LINKED_BRANCHES_QUERY = (
    "query($owner: String!, $name: String!, $number: Int!) { repository(owner: $owner, "
    "name: $name) { issue(number: $number) { linkedBranches(first: 100) { nodes { ref { name } } } } } }"
)
# The feature path of a Phase marker, taken from the one format `roadmap_issues` writes.
PHASE_MARKER = re.compile(
    re.escape(roadmap_issues.phase_marker("FEATURE", "KEY"))
    .replace("FEATURE", r"(?P<feature>[^#\s]+)").replace("KEY", r"phase-\d+")
)
# A feature directory as a Phase marker names it: one plain folder under specs/, never `..`.
FEATURE_PATH = re.compile(r"specs/[A-Za-z0-9][A-Za-z0-9._-]*")
FEATURE_FILES = ("tasks.md", "plan.md")
MAIN_REF = "origin/main"


class Counts(NamedTuple):
    typed_issues: int
    features: int
    without_citations: int
    skipped_untrusted: int

    @property
    def compared(self):
        return self.typed_issues + self.features

    @property
    def nothing_compared(self):
        return self.compared - self.without_citations == 0


def gh_read(what, *args):
    """A `gh` read that raises `ReadError` naming `what` when it fails."""
    result = gh(*args, check=False)
    if result.returncode != 0:
        raise ReadError(f"could not read {what}: {result.stderr.strip()}")
    return result.stdout


class TooManyPagesError(ReadError):
    """A listing has more pages than the caller allows."""


ISSUES_PER_PAGE = 100


def is_issue_number(value):
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def issue_fields(issue):
    """The fields of `ISSUE_FIELDS`, taken from a raw issue of the REST API."""
    return {"number": issue["number"], "title": issue["title"], "body": issue["body"],
            "author": (issue.get("user") or {}).get("login"),
            "author_association": issue.get("author_association"),
            "labels": [label["name"] for label in issue.get("labels") or []]}


def list_open_issues_capped(api, max_pages):
    """Open issues, pull requests dropped, at most `max_pages` pages of them read."""
    issues = []
    for page in range(1, max_pages + 2):
        text = gh_read("the open issues", "api",
                       f"{api}/issues?state=open&per_page={ISSUES_PER_PAGE}&page={page}")
        try:
            batch = json.loads(text)
            if not isinstance(batch, list):
                raise ValueError("not a list")
            if page > max_pages:
                if batch:
                    raise TooManyPagesError(
                        f"could not read the open issues: more than {max_pages} pages")
                break
            issues += [issue_fields(issue) for issue in batch if not issue.get("pull_request")]
        except (ValueError, KeyError, TypeError, AttributeError):
            raise ReadError("could not read the open issues: unexpected answer") from None
        if len(batch) < ISSUES_PER_PAGE:
            break
    return issues


def list_open_issues(api, max_pages=None):
    """Open issues, pull requests dropped, every page read (at most `max_pages` when given)."""
    if max_pages is not None:
        return list_open_issues_capped(api, max_pages)
    output = gh_read("the open issues", "api", "--paginate", f"{api}/issues?state=open&per_page=100",
                     "--jq", f".[] | select(.pull_request == null) | {ISSUE_FIELDS}")
    return [json.loads(line) for line in output.splitlines()]


def linked_branches(api, number):
    owner, name = api.removeprefix("repos/").split("/", 1)
    output = gh_read(f"the branches linked to #{number}", "api", "graphql", "-f",
                     f"query={LINKED_BRANCHES_QUERY}", "-f", f"owner={owner}", "-f", f"name={name}",
                     "-F", f"number={number}")
    nodes = json.loads(output)["data"]["repository"]["issue"]["linkedBranches"]["nodes"]
    return [node["ref"]["name"] for node in nodes if node.get("ref")]  # a deleted branch has no ref


NOT_FOUND = re.compile(r"\(HTTP 404\)|\bNot Found\b")


def decode_file(answer, where):
    """The text of a contents API answer; anything but a small base64 file is a read error."""
    if not (isinstance(answer, dict) and answer.get("type") == "file"
            and answer.get("encoding") == "base64" and isinstance(answer.get("content"), str)):
        raise ReadError(f"could not read {where}: GitHub did not return the file's text")
    try:
        return base64.b64decode(answer["content"]).decode("utf-8", "replace")
    except ValueError:
        raise ReadError(f"could not read {where}: the file's text is not valid") from None


def read_branch_file(api, branch, path):
    """A file of a branch through the contents API; None when the branch has no such file."""
    url = f"{api}/contents/{quote(path)}?ref={quote(branch, safe='/')}"
    result = gh("api", url, check=False)
    where = f"{path} on {branch}"
    if result.returncode != 0:
        if NOT_FOUND.search(result.stderr):
            return None
        raise ReadError(f"could not read {where}: {result.stderr.strip()}")
    try:
        answer = json.loads(result.stdout)
    except ValueError:
        raise ReadError(f"could not read {where}: GitHub's answer was not understood") from None
    return decode_file(answer, where)


def read_main_file(root, path):
    """A file of `origin/main`; None when it is not there."""
    result = run("git", "show", f"{MAIN_REF}:{path}", cwd=root)
    return result.stdout if result.returncode == 0 else None


def require_main_ref(root):
    """Stops when `origin/main` is not fetched: its files cannot be read, and a feature whose files
    cannot be read must not look like one that names none."""
    result = run("git", "rev-parse", "--verify", "--quiet", f"refs/remotes/{MAIN_REF}^{{commit}}",
                 cwd=root)
    if result.returncode != 0:
        raise ReadError(f"could not read {MAIN_REF}: run git fetch origin")


def feature_citations(api, root, feature, numbers, tracked):
    """Citations of a feature: `tasks.md` and `plan.md` on every linked branch and on main, united."""
    branches = []
    for number in numbers:
        branches += [b for b in linked_branches(api, number) if b not in branches]
    readers = [lambda path, b=b: read_branch_file(api, b, path) for b in branches]
    readers.append(lambda path: read_main_file(root, path))
    citations = {}
    for read in readers:
        for name in FEATURE_FILES:
            text = read(f"{feature}/{name}")
            if text is None:
                continue
            found = plan_citations(text, tracked) if name == "plan.md" else extract_citations(text, tracked)
            citations.update(dict.fromkeys(found))
    return list(citations)


def read_items(api, root=ROOT, tracked=None, max_pages=None, before_features=None):
    """The open typed issues and features in progress, with the counts of the comparison.

    `max_pages` caps the pages of issues read (a `ReadError` past it; default: unlimited).
    `before_features`, when given, is called once before the first feature is read from GitHub
    (it may raise to stop the read, for example when a quota is low).
    """
    tracked = tracked_files(root) if tracked is None else tracked
    typed, features, skipped = [], {}, 0
    for issue in list_open_issues(api, max_pages):
        if not is_issue_number(issue.get("number")):
            raise ReadError("could not read the open issues: unexpected answer")
        body = issue.get("body") or ""
        marker = PHASE_MARKER.search(body)
        if not (marker or issue["title"].startswith(TYPED_PREFIXES)):
            continue
        if marker and not FEATURE_PATH.fullmatch(marker.group("feature")):
            continue  # not a feature folder: not compared and not counted
        if not roadmap_issues.is_trusted_author(issue):
            skipped += 1
        elif marker:
            features.setdefault(marker.group("feature"), []).append(issue["number"])
        else:
            typed.append(WorkItem(f"#{issue['number']}", "typed-issue",
                                  extract_citations(body, tracked), "issue body"))
    if features:
        require_main_ref(root)
        if before_features:
            before_features()
    items = typed + [
        WorkItem(feature, "feature", feature_citations(api, root, feature, numbers, tracked),
                 f"{' and '.join(FEATURE_FILES)} on linked branches and {MAIN_REF}",
                 tuple(numbers))
        for feature, numbers in features.items()
    ]
    items.sort(key=lambda item: item_sort_key(item.id))
    return items, count_items(items, skipped)


def count_items(items, skipped):
    return Counts(
        sum(1 for item in items if item.kind == "typed-issue"),
        sum(1 for item in items if item.kind == "feature"),
        sum(1 for item in items if not item.citations),
        skipped,
    )


# -- the report lines ---------------------------------------------------------------------------

ADVICE = {
    SAME_LINES: "don't work on both at once",
    SAME_AREA: "do one after the other",
    SAME_FILE: "fine in parallel, expect merge conflicts",
}
LABELS = {SAME_LINES: "the same lines", SAME_AREA: "nearby lines", SAME_FILE: "the same file"}
NOTHING_COMPARED = (
    "Nothing compared: no open issue or feature in progress names a file in this repository."
)


PULL_REQUEST_ID = "PR #"


def item_sort_key(item_id):
    """Issues by number, then pull requests by number (`PR #9` before `PR #10`), then features by name."""
    if item_id.startswith("#"):
        return (0, int(item_id[1:]), "")
    if item_id.startswith(PULL_REQUEST_ID):
        return (1, int(item_id[len(PULL_REQUEST_ID):]), "")
    return (2, 0, item_id)


def span(citation):
    if citation.start == citation.end:
        return str(citation.start)
    return f"{citation.start}-{citation.end}"


def in_id_order(overlap):
    """The overlap with its two items, and the ranges that go with them, in ID order."""
    if item_sort_key(overlap.items[0]) <= item_sort_key(overlap.items[1]):
        return overlap
    return overlap._replace(items=overlap.items[::-1], evidence=overlap.evidence[::-1])


def shown(path):
    """A path as written in a report. A root file gets `./`, because a bare name counts only when
    exactly one tracked file has it (research R6), so it would not read back to the same file."""
    return path if "/" in path else f"./{path}"


def path_phrase(path, cls):
    """What follows the class label: the path in backticks, after "in" unless the class is the file."""
    return f" `{shown(path)}`" if cls == SAME_FILE else f" in `{shown(path)}`"


def overlap_line(overlap, me=None, name=path_phrase):
    """One overlap as a line. With `me`, only the other item is named, with its own range.
    `name(path, cls)` is the text after the class label that names the path (default: `path_phrase`)."""
    overlap = in_id_order(overlap)
    if me:
        index = 1 if overlap.items[0] == me else 0
        who, verb = overlap.items[index], "changes"
        ranges = [overlap.evidence[index]]
    else:
        who, verb = " and ".join(overlap.items), "change"
        ranges = list(overlap.evidence)
    place = f"{LABELS[overlap.cls]}{name(overlap.path, overlap.cls)}"
    if overlap.cls != SAME_FILE:
        place += f" ({' and '.join(map(span, ranges))})"
    return f"{who} {verb} {place}: {ADVICE[overlap.cls]}"


def sorted_overlaps(overlaps):
    overlaps = [in_id_order(o) for o in overlaps]
    return sorted(overlaps, key=lambda o: (CLASSES.index(o.cls), *map(item_sort_key, o.items)))


def counts_text(counts):
    return (f"{counts.typed_issues} issues and {counts.features} features in progress "
            f"({counts.without_citations} name no files; "
            f"skipped {counts.skipped_untrusted} from outside contributors)")


def counts_line(counts):
    return f"Compared {counts_text(counts)}."


# -- the report ---------------------------------------------------------------------------------

DEFAULT_PROFILE = "default"
ESCALATED_PROFILE = "critical-review"


class Failure(NamedTuple):
    name: str
    outcome: str
    paths: list


class BlastConfig(NamedTuple):
    routes: dict  # route name -> profile name; empty: no route table set
    failures: list  # of Failure; empty: no list set
    # route name -> path patterns; empty list for a route without paths. The default is read-only,
    # so no two configurations share a mutable dict.
    route_paths: dict = MappingProxyType({})


class Report(NamedTuple):
    item: str
    files: list  # Citations
    route: str  # "none" when no route table is set
    profile: str  # the route's, or `critical-review` when escalated
    in_reach: list | None  # Failures in reach; None when no list is set
    contract_change: bool
    overlaps: list  # overlaps that involve `item`
    counts: Counts

    @property
    def escalated(self):
        return bool(self.in_reach) or self.contract_change


def blast_config(context):
    """The routes and irreversible failures of a parsed `project-context.toml` (both optional)."""
    section = context.get("blast_radius", {})
    failures = [Failure(f["name"], f["outcome"], list(f["paths"]))
                for f in section.get("irreversible_failures", [])]
    routes = section.get("routes", {})
    return BlastConfig(
        {name: project_context.route_profile(value) for name, value in routes.items()},
        failures,
        {name: list(value.get("paths", [])) if isinstance(value, dict) else []
         for name, value in routes.items()},
    )


def load_blast_config(root):
    """The validated configuration of the repository at `root`, read once.

    A repository without a project context has nothing set. A file that cannot be read, a bad
    `[blast_radius]` section or a route whose profile `agents.toml` does not define is a
    `UsageError` (exit 1) naming the problem.
    """
    try:
        context = project_context.load_context(Path(root) / "project-context.toml")
    except FileNotFoundError:
        return BlastConfig({}, [])
    except (OSError, ValueError) as error:  # ValueError includes TOML errors
        reason = error.strerror if isinstance(error, OSError) and error.strerror else error
        raise UsageError(f"project-context.toml: {reason}") from None
    try:
        project_context.check_route_profiles(context, root)
    except project_context.AgentsFileError as error:
        raise UsageError(str(error)) from None
    except ValueError as error:
        raise UsageError(f"project-context.toml: {error}") from None
    return blast_config(context)


def failures_in_reach(config, files, names):
    """Failures a cited file matches, plus those named by `names`, in configuration order."""
    known = {failure.name for failure in config.failures}
    for name in names:
        if name not in known:
            raise UsageError(f"--in-reach {name}: not an irreversible failure in project-context.toml"
                             if known else
                             f"--in-reach {name}: project-context.toml sets no irreversible failures")
    return [failure for failure in config.failures
            if failure.name in names
            or any(path_globs.matches(pattern, citation.path)
                   for pattern in failure.paths for citation in files)]


def choose_route(config, route):
    """The route and its profile; no table means `none` and `default`."""
    if not config.routes:
        if route:
            raise UsageError(f"--route {route}: project-context.toml sets no route table")
        return "none", DEFAULT_PROFILE
    if not route:
        raise UsageError(f"--route is required; choose one of: {', '.join(config.routes)}")
    if route not in config.routes:
        raise UsageError(f"--route {route}: not a configured route; choose one of: "
                         f"{', '.join(config.routes)}")
    return route, config.routes[route]


def build_report(item_id, files, items, skipped, config, route=None, in_reach=(),
                 contract_change=False):
    """The report for `item_id` with `files` as a draft of it, compared with the open `items`."""
    route, profile = choose_route(config, route)
    # Look the names up even when no list is set, so `--in-reach` is an error then, not ignored.
    reach = failures_in_reach(config, files, set(in_reach))
    if not config.failures:
        reach = None  # no list set: not the same as none in reach
    draft = WorkItem(item_id, "draft", list(files), "draft")
    items = with_draft(items, draft)
    counts = count_items([item for item in items if item.kind != "draft"], skipped)
    report = Report(item_id, list(files), route, profile, reach, contract_change,
                    sorted_overlaps(o for o in find_overlaps(items) if item_id in o.items),
                    counts)
    if report.escalated:
        report = report._replace(profile=ESCALATED_PROFILE)
    return report


ESCALATION = ("needs a `## Plan` section in this issue and a `critical-review` review "
              "before the branch starts.")
PLAN_ESCALATION = "needs a `critical-review` review of this plan before the branch starts."


def cited(citation):
    if citation.start is None:
        return f"`{shown(citation.path)}`"
    return f"`{shown(citation.path)}:{span(citation)}`"


def provenance_line(report):
    return (f"<!-- blast-radius: route={report.route} profile={report.profile} "
            f"compared={report.counts.compared} -->")


def sentence(text):
    """The text as a sentence: a full stop unless it already ends in one, `!` or `?`."""
    return text if text.endswith((".", "!", "?")) else f"{text}."


def render_block(report, plan=False):
    """The `## Blast radius` block of a typed issue's body, ending with the provenance line.

    With `plan`, the section of a `plan.md`: the same lines, except that the lines about
    irreversible failures are sentences, not bullets, and the escalation line names the plan.
    """
    if report.in_reach is None:
        reach = ["No irreversible-failure list is set." if plan else
                 "- Irreversible failures: no list set."]
    elif report.in_reach:
        reach = [f"{'' if plan else '- '}Irreversible failure in reach: {failure.name} — "
                 f"{sentence(failure.outcome)}" for failure in report.in_reach]
        if plan:  # sentences on consecutive lines would render as one paragraph
            reach = [part for line in reach for part in (line, "")][:-1]
    else:
        reach = ["No irreversible failure is in reach." if plan else
                 "- Irreversible failures: none in reach."]
    if report.escalated:
        reason = "shared contract changes; " if report.contract_change else ""
        reach.append(f"- Escalated: {reason}{PLAN_ESCALATION if plan else ESCALATION}")
    overlaps = "; ".join(overlap_line(o, report.item) for o in report.overlaps) or "none"
    files = ", ".join(map(cited, report.files)) or "none"
    return "\n".join([
        "## Blast radius",
        "",
        *reach,
        f"- Files: {files}",
        f"- Route: {report.route} · profile: {report.profile}",
        f"- Overlaps: {overlaps}",
        f"- Compared: {counts_text(report.counts)}",
        "",
        provenance_line(report),
    ])


def render_section(report):
    """The `## Blast radius` section of a `plan.md` (`render_block` with `plan`)."""
    return render_block(report, plan=True)


# -- finding and replacing the block in a body ---------------------------------------------------

HEADING = re.compile(r" {0,3}## Blast radius[ \t]*")
PROVENANCE = re.compile(
    r" {0,3}<!-- blast-radius: route=\S+ profile=\S+ compared=\d+ -->[ \t]*"
)
FENCE_OPEN = re.compile(r" {0,3}(`{3,}|~{3,})(.*)")


def fenced_lines(lines):
    """For each line, whether it is part of a fenced code block (fence lines included).

    A fence opens with three or more backticks or tildes (a backtick fence's info string has no
    backtick) and closes with a line of the same character, at least as long, and nothing else.
    An unclosed fence runs to the end, as in CommonMark. Fences are also found after a lone "\\r",
    which CommonMark treats as a line break; a line is fenced when any part of it is. One exception
    to CommonMark's fences (research R8, see `scan`): from an HTML-block line up to the next blank
    line, fence-looking lines are not fences, because GitHub reads them as part of the HTML block.
    """
    return fence_state(lines)[0]


def fence_state(lines):
    """`fenced_lines` and the fence marker still open after the last line (None when closed)."""
    flags, _, marker, _ = scan(lines)
    return flags, marker


HTML_BLOCK_LINE = re.compile(r" {0,3}</?[A-Za-z]")
BACKTICK_RUN = re.compile(r"`+")
LINE_COMMENT = "line"  # a comment opened by a line comment; any other open comment is OTHER_COMMENT
OTHER_COMMENT = "other"


def scan_text(text, comment, html_block):
    """Read one line from left to right with the comment state `comment` (None, `LINE_COMMENT` or
    `OTHER_COMMENT`) and return the state at its end (research R8). Fences are not handled here."""
    i = 0
    while i < len(text):
        if comment == LINE_COMMENT:
            end = text.find("-->", i)
            if end < 0:
                return comment
            comment, i = None, end + 3
            continue
        if text[i] == "`":
            run = BACKTICK_RUN.match(text, i).group()
            i += len(run)
            for later in BACKTICK_RUN.finditer(text, i):
                if len(later.group()) == len(run):  # a code span: its text opens nothing
                    i = later.end()
                    break
            continue
        if text.startswith("<!--", i):
            is_line_comment = i == 0 and not html_block
            if comment == OTHER_COMMENT and not is_line_comment:
                i += 4
                continue
            end = text.find("-->", i + 2)  # so `<!-->` and `<!--->` close on their own line
            if end >= 0:  # closed on its own line: it opens nothing, and a line comment closes
                comment, i = None, end + 3
            else:
                return LINE_COMMENT if is_line_comment else OTHER_COMMENT
            continue
        i += 1
    return comment


def scan(lines):
    """`(fenced, hidden, marker, comment)` for the lines: whether each line is part of a fenced code
    block, whether an HTML comment was open when each line began, the fence marker still open after
    the last line (None when closed), and whether a comment is still open there. The rule is
    research R8: one comment state, no nesting, each line read left to right. Outside code fences
    and code spans, a `<!--` not followed by `-->` later on its line opens a comment. A line comment
    (a `<!--` in column 0 when no line since the last blank line starts, after up to three spaces,
    with `<` and a letter or `/`, not counting lines in a fence or starting inside an open line
    comment) closes at the first `-->`, and while it is open a `<!--`, fence lines and backticks do
    not count. From an HTML-block line up to the next blank line, fence lines do not count either
    (GitHub reads them as part of the HTML block), so a `<!--` there opens the other kind. Any
    other open comment stays open through later `-->` lines, fences and code spans still count,
    and only a line comment that closes closes it."""
    flags, hidden, marker, comment = [], [], None, None
    html_block = False
    for line in lines:
        fenced = False
        hidden.append(comment is not None)
        # A lone carriage return is a line break too (CommonMark), so each part is a line.
        for text in line.rstrip("\r").split("\r"):
            in_line_comment, in_fence = comment == LINE_COMMENT, False
            if comment != LINE_COMMENT and marker is not None:
                fenced = in_fence = True
                if re.fullmatch(rf" {{0,3}}{re.escape(marker[0])}{{{len(marker)},}}[ \t]*", text):
                    marker = None
            else:
                # fence lines do not count in an HTML block, nor in a line comment
                skip = comment == LINE_COMMENT or html_block
                opened = None if skip else FENCE_OPEN.fullmatch(text)
                if opened and not (opened.group(1)[0] == "`" and "`" in opened.group(2)):
                    marker = opened.group(1)
                    fenced = in_fence = True
                else:
                    comment = scan_text(text, comment, html_block)
            if not text.strip(" \t"):  # only spaces and tabs make a line blank (CommonMark)
                html_block = False
            elif not (in_fence or in_line_comment) and HTML_BLOCK_LINE.match(text):
                html_block = True
        flags.append(fenced)
    return flags, hidden, marker, comment is not None


ISSUE_BLOCK_OPENINGS = (
    "- Irreversible failure in reach: ", "- Irreversible failures: ", "- Escalated: ",
    "- Files: ", "- Route: ", "- Overlaps: ", "- Compared: ",
)  # contracts/report-format.md "Line openings", issue-body block
PLAN_SECTION_OPENINGS = ISSUE_BLOCK_OPENINGS + ("Irreversible failure in reach: ",)
PLAN_SECTION_LINES = ("No irreversible failure is in reach.", "No irreversible-failure list is set.")  # the whole lines (not prefixes) the `plan.md` section adds
COMPLEXITY_HEADING = re.compile(r" {0,3}## Complexity Tracking[ \t]*")


def block_bounds(lines):
    """The (first, last) line numbers of the heading and provenance line that bound the block:
    the last provenance line outside code fences and the nearest `## Blast radius` heading outside
    code fences before it. None when there is no such pair. The region may not be well formed."""
    fenced = fenced_lines(lines)
    outside = [i for i, line in enumerate(lines) if not fenced[i]]
    ends = [i for i in outside if PROVENANCE.fullmatch(lines[i].rstrip("\r"))]
    if not ends:
        return None
    end = ends[-1]
    starts = [i for i in outside if i < end and HEADING.fullmatch(lines[i].rstrip("\r"))]
    return (starts[-1], end) if starts else None


def well_formed(lines, bounds, openings=ISSUE_BLOCK_OPENINGS, whole=()):
    """Whether every line between the heading and the provenance line is blank, opens like a line
    the script writes or (for `whole`) is exactly a line it writes. A lone carriage return inside a
    line is a line break, so such a line holds text the script did not write."""
    first, last = bounds
    return all("\r" not in line.rstrip("\r")
               and (not line.strip() or line.startswith(openings) or line.rstrip("\r") in whole)
               for line in lines[first + 1:last])


NOT_WELL_FORMED = "not well formed"
HIDDEN = "hidden"


def classify_block(lines, openings=ISSUE_BLOCK_OPENINGS, whole=()):
    """`(bounds, reason)`: the heading and provenance line that bound the block (None when there
    is no such pair) and why the region between them is left in place: `None` when the script may
    replace it, `NOT_WELL_FORMED` when it has lines the script did not write, or `HIDDEN` when it
    is well formed but an HTML comment is still open at its heading, so GitHub hides it (a visible
    new block is added, and the next run replaces that one). A block that is both is
    `NOT_WELL_FORMED`. Both `replace_block` and the note of `issue_block` read this, so they
    cannot disagree."""
    bounds = block_bounds(lines)
    if not bounds:
        return None, None
    if not well_formed(lines, bounds, openings, whole):
        return bounds, NOT_WELL_FORMED
    return bounds, HIDDEN if scan(lines)[1][bounds[0]] else None


def comment_is_open(lines):
    """Whether the lines end inside an HTML comment (`scan`)."""
    return scan(lines)[3]


def replace_block(body, block, openings=ISSUE_BLOCK_OPENINGS, whole=(), before=None):
    """`body` with its Blast radius block replaced by `block`, or `block` added.

    A new block goes at the end, or, when `before` (a pattern) is given, before its first match
    that is outside code fences and HTML comments and after any block left in place.

    Only the lines from the heading to the provenance line are replaced, and only when they are
    well formed; everything else is kept byte for byte, and a region that is not well formed is
    left in place with the new block appended. Lines are split on "\\n" only, so the kept text
    is exact; a lone "\\r", which a renderer also treats as a line break, makes a line fenced or
    not well formed (`fence_state`, `well_formed`) and so is never replaced.
    """
    lines = body.split("\n")
    bounds, reason = classify_block(lines, openings, whole)
    if bounds and reason is None:
        first, last = bounds
        carriage_return = "\r" if lines[last].endswith("\r") else ""  # the line end is not the block's
        return "\n".join(lines[:first] + [block + carriage_return] + lines[last + 1:])
    if not body:
        return block
    if before:
        fenced, hidden, _, _ = scan(lines)
        for i in range(bounds[1] + 1 if bounds else 0, len(lines)):
            if not fenced[i] and not hidden[i] and before.fullmatch(lines[i].rstrip("\r")):
                head = "\n".join(lines[:i]) + "\n" if i else ""
                gap = "" if not head or re.search(r"\n\r?\n\Z", head) else "\n"
                return f"{head}{gap}{block}\n\n" + "\n".join(lines[i:])
    marker = fence_state(lines)[1]
    if marker:  # the body ends inside a code fence: close it, so the block is not part of it
        body += ("" if body.endswith("\n") else "\n") + marker + "\n"
    if comment_is_open(body.split("\n")):  # likewise an open HTML comment, which would hide it
        # the closing form of research R8: a blank line, then a `<!-- -->` line
        body += ("" if body.endswith("\n") else "\n") + "\n<!-- -->\n"
    blank_line = re.search(r"\n\r?\n\Z", body)
    separator = "" if blank_line else "\n" if body.endswith("\n") else "\n\n"
    return f"{body}{separator}{block}"


def replace_section(body, section):
    """`replace_block` for a `plan.md`: its line openings, and a new section goes before a
    `## Complexity Tracking` heading."""
    return replace_block(body, section, PLAN_SECTION_OPENINGS, PLAN_SECTION_LINES, COMPLEXITY_HEADING)


# -- the collisions command ---------------------------------------------------------------------


class UsageError(Exception):
    """A usage or configuration problem: exit 1."""


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise UsageError(message)


def normalize_id(value):
    """`123` and `#123` name issue 123; `specs/<dir>` names a feature."""
    value = value.strip()
    number = re.fullmatch(r"#?0*(\d{1,9})", value)  # no leading zeros; a bounded length
    if number:
        return f"#{number.group(1)}"
    if value.startswith("specs/") and len(value.rstrip("/")) > len("specs/"):
        return value.rstrip("/")
    raise UsageError(f"{display_text.quoted(value)} is not an issue number or a feature directory such as specs/001-name")


def repository_api():
    name = gh_read("the repository name", "repo", "view", "--json", "nameWithOwner",
                   "--jq", ".nameWithOwner")
    return f"repos/{name.strip()}"


def with_draft(items, draft):
    """The open items with the draft in front; it replaces an open item with the same id."""
    return [draft] + [item for item in items if item.id != draft.id]


def collisions(args, root, api):
    draft_id = normalize_id(args.as_id) if args.as_id else None
    item_id = normalize_id(args.item) if args.item else draft_id
    draft = None
    tracked = tracked_files(root)
    if draft_id:
        path = Path(args.draft)
        if not path.is_file():
            raise UsageError(f"draft file not found: {args.draft}")
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            raise UsageError(f"cannot read draft file {path}: not UTF-8 text") from None
        except OSError as error:
            raise UsageError(f"cannot read draft file {path}: {error.strerror or error}") from None
        draft = WorkItem(draft_id, "draft", plan_citations(text, tracked), "draft file")
    load_blast_config(root)  # stops on a bad section; the collisions need nothing from it
    items, counts = read_items(api or repository_api(), root, tracked)
    if draft:
        items = with_draft(items, draft)
    # The item being checked is out of the counts, whether it is the draft or an open item.
    own = [i for i in items if i.kind == "draft" or (not draft and i.id == item_id)]
    if own:
        counts = count_items([i for i in items if i not in own], counts.skipped_untrusted)
    print("\n".join(report_lines(items, counts, item_id) + [counts_line(counts)]))


def report_lines(items, counts, item_id, prefix=""):
    """The overlap lines (each after `prefix`), or one line saying why there is nothing to report."""
    if item_id:
        wanted = next((item for item in items if item.id == item_id), None)
        if wanted is None:
            return [f"{item_id} is not an open issue or feature in progress."]
        if not wanted.citations:
            return [f"Nothing compared: {item_id} names no file in this repository."]
    overlaps = sorted_overlaps(find_overlaps(items))
    if item_id:
        overlaps = [o for o in overlaps if item_id in o.items]
    if overlaps:
        return [prefix + overlap_line(o) for o in overlaps]
    return [NOTHING_COMPARED if counts.nothing_compared else "No overlap."]


# -- the recheck command ------------------------------------------------------------------------


def inside(path, root):
    return path.resolve().is_relative_to(root.resolve())


def feature_folder(feature_id, root):
    """The folder of a feature in the working tree; a usage error when it is not one inside `root`."""
    folder = root / feature_id
    if not FEATURE_PATH.fullmatch(feature_id) or not folder.is_dir() or not inside(folder, root):
        raise UsageError(f"{feature_id} is not a feature folder in this repository")
    return folder


def feature_draft(feature_id, folder, root, tracked):
    """The working tree's `tasks.md` and `plan.md` of a feature, as a draft of its open item."""
    citations = {}
    for name in FEATURE_FILES:
        path = folder / name
        if not path.is_file():
            continue
        if not inside(path, root):
            raise UsageError(f"{feature_id}/{name} is not a file inside this repository")
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError) as error:
            raise ReadError(f"could not read {feature_id}/{name}: "
                            f"{getattr(error, 'strerror', None) or 'not UTF-8 text'}") from None
        found = plan_citations(text, tracked) if name == "plan.md" else extract_citations(text, tracked)
        citations.update(dict.fromkeys(found))
    return WorkItem(feature_id, "draft", list(citations), "working tree")


def recheck(args, root, api):
    """Print the overlaps of one item as warnings. Never blocks: a failure to read is exit 2."""
    if args.feature:
        item_id = normalize_id(args.feature)
        if item_id.startswith("#"):
            raise UsageError(f"{display_text.quoted(args.feature)} is not a feature directory such as specs/001-name")
    else:
        item_id = normalize_id(args.issue)
        if not item_id.startswith("#"):
            raise UsageError(f"{display_text.quoted(args.issue)} is not an issue number")
    # No load_blast_config: a never-blocking warning must not exit 1 on a broken [blast_radius]
    # section, and recheck uses nothing from it.
    folder = feature_folder(item_id, root) if args.feature else None  # before any gh call
    try:
        tracked = tracked_files(root)
        api = api or repository_api()
        if args.feature:
            draft = feature_draft(item_id, folder, root, tracked)
        else:
            body = read_open_issue(api, item_id[1:]).body
            if PHASE_MARKER.search(body):
                raise UsageError(f"{item_id} is a Phase issue; use --feature <feature dir> "
                                 "(for example specs/001-name) for it")
            draft = WorkItem(item_id, "draft", extract_citations(body, tracked), "issue body")
        items, counts = read_items(api, root, tracked)
        items = with_draft(items, draft)
        counts = count_items([i for i in items if i.kind != "draft"], counts.skipped_untrusted)
        lines = report_lines(items, counts, item_id, "Warning: ") + [counts_line(counts)]
    except UsageError:
        raise
    except ReadError as error:
        print(error_text(f"Blast radius recheck could not run: {error}"))
        return 2
    except Exception as error:  # nothing may fall through to main's message, which has no such line
        print(error_text(f"Blast radius recheck could not run: something went wrong: {error}"))
        return 2
    print("\n".join(lines))
    return 0


# -- the issue-block command --------------------------------------------------------------------


def parse_files(entries, tracked):
    """The citations of `--files` entries. Each must be exactly one tracked file, optionally with a
    line range, so the block never lists a file the report would ignore. A bare name that is a
    tracked root file names it even when other files share its name; any other bare name must be
    unique."""
    known = set(tracked)
    citations = {}
    for entry in entries:
        token = TOKEN.fullmatch(entry)
        path = entry.split(":", 1)[0].rstrip(".")
        exact = "/" not in path and path in known
        found = extract_citations("./" + entry if exact else entry, tracked) if token else []
        if len(found) != 1:
            raise UsageError(f"--files {display_text.quoted(entry)}: not exactly one tracked file "
                             "(write PATH, PATH:N or PATH:N-M)")
        if found[0].start is None and token.group(1) is not None:
            print(f"Note: {entry} is wider than {WHOLE_FILE_RANGE} lines, so it is cited as the "
                  "whole file.", file=sys.stderr)
        citations[found[0]] = None
    return list(citations)  # only exact duplicates are dropped, as when an issue body is read


class OpenIssue(NamedTuple):
    body: str
    insider: bool  # opened by a bot or a repository insider; labels do not count (research R4)


def read_open_issue(api, number):
    """The `OpenIssue` `number`. A missing, closed or pull request number is a usage error;
    anything that cannot be read is a `ReadError`."""
    result = gh("api", f"{api}/issues/{number}", check=False)
    if result.returncode != 0:
        if NOT_FOUND.search(result.stderr):
            raise UsageError(f"#{number} is not an issue in this repository")
        raise ReadError(f"could not read #{number}: {result.stderr.strip()}")
    try:
        issue = json.loads(result.stdout)
        state, body = issue["state"], issue.get("body") or ""
    except (ValueError, KeyError, TypeError):
        raise ReadError(f"could not read #{number}: GitHub's answer was not understood") from None
    if "pull_request" in issue:
        raise UsageError(f"#{number} is a pull request, not an issue")
    if state != "open":
        raise UsageError(f"#{number} is not open")
    login = (issue.get("user") or {}).get("login") or ""
    insider = (login.endswith("[bot]")
               or issue.get("author_association") in roadmap_issues.TRUSTED_ASSOCIATIONS)
    return OpenIssue(body if isinstance(body, str) else "", insider)


def write_issue_body(api, number, body):
    """Write `body` through the API path the reads use (`gh issue edit` follows `GH_REPO`, while
    the repository name comes from `gh repo view`); the temporary file is always removed.
    `-F body=@file` sends the file's text as a string, never as a number, `true` or `null`."""
    handle = tempfile.NamedTemporaryFile("wb", suffix=".md", delete=False)
    try:
        with handle:
            handle.write(body.encode("utf-8"))
        result = gh("api", "-X", "PATCH", f"{api}/issues/{number}", "-F", f"body=@{handle.name}",
                    check=False)
    finally:
        Path(handle.name).unlink(missing_ok=True)
    if result.returncode != 0:
        raise WriteError(f"Could not write the Blast radius block to #{number}: "
                         f"{result.stderr.strip()}")


def left_in_place_note(noun, where, reason, outcome):
    """Tell on stderr why an existing block or section was left in place (`classify_block`)."""
    if reason == NOT_WELL_FORMED:
        print(f"The existing Blast radius {noun} in {where} has lines the command did not "
              f"write, so it was left in place and a new {noun} {outcome}.", file=sys.stderr)
    elif reason == HIDDEN:
        print(f"The existing Blast radius {noun} in {where} may be hidden under an HTML comment "
              f"left open above it, so it was left in place and a new {noun} {outcome}.",
              file=sys.stderr)


def issue_block(args, root, api):
    item_id = normalize_id(args.number)
    if not item_id.startswith("#"):
        raise UsageError(f"{display_text.quoted(args.number)} is not an issue number")
    config = load_blast_config(root)
    tracked = tracked_files(root)
    files = parse_files(args.files, tracked)
    # Check the options before anything is read from GitHub.
    build_report(item_id, files, [], 0, config, args.route, args.in_reach, args.contract_change)
    api = api or repository_api()
    items, counts = read_items(api, root, tracked)
    issue = read_open_issue(api, item_id[1:])  # last, so the read-modify-write window is short
    body = issue.body
    if args.apply and not issue.insider:
        raise UsageError(f"{item_id} was opened by someone outside the project, so its body was "
                         f"not changed. File a typed issue owned by the project that links to "
                         f"{item_id}, and write the block there.")
    report = build_report(item_id, files, items, counts.skipped_untrusted, config, args.route,
                          args.in_reach, args.contract_change)
    block = render_block(report)
    reason = classify_block(body.split("\n"))[1]

    def notes(outcome):
        left_in_place_note("block", item_id, reason, outcome)

    if args.apply:
        # Read again just before writing, so an edit made since the first read is not lost; only
        # the moment between this read and the write is left open.
        if read_open_issue(api, item_id[1:]).body != body:
            raise WriteError(f"{item_id} changed after it was read, so nothing was written. "
                             "Run the command again.")
        write_issue_body(api, item_id[1:], replace_block(body, block))
        print(block)  # only after the write succeeded
        notes("was added")
        print(f"Wrote the Blast radius block to {item_id}.")
    else:
        print(block)
        if issue.insider:
            notes("would be added")
        else:  # --apply would write nothing, so no note about what it would add
            print(f"{item_id} was opened by someone outside the project, so --apply would not "
                  "change it.", file=sys.stderr)


def read_plan(path, name, root):
    """The text of `plan.md` exactly as stored (no line-end translation); a usage error when the
    file is not one inside `root`, a `ReadError` when it cannot be read."""
    if not path.is_file() or not inside(path, root):
        raise UsageError(f"{name} is not a file inside this repository")
    try:
        return path.read_bytes().decode("utf-8")
    except (UnicodeDecodeError, OSError) as error:
        raise ReadError(f"could not read {name}: "
                        f"{getattr(error, 'strerror', None) or 'not UTF-8 text'}") from None


def write_plan(path, name, text):
    """Replace `path` with `text` in one step, so a failed write leaves `plan.md` as it was."""
    temporary = None
    try:
        with tempfile.NamedTemporaryFile("wb", dir=path.parent, prefix=".plan-", suffix=".tmp",
                                         delete=False) as handle:
            temporary = Path(handle.name)
            handle.write(text.encode("utf-8"))
        shutil.copymode(path, temporary)
        os.replace(temporary, path)
    except OSError as error:
        if temporary:
            temporary.unlink(missing_ok=True)
        raise WriteError(f"Could not write the Blast radius section to {name}: "
                         f"{error.strerror or error}") from None


def plan_section(args, root, api):
    item_id = normalize_id(args.feature_dir)
    folder = feature_folder(item_id, root)  # a usage error when it is not a feature folder
    name = f"{item_id}/plan.md"
    config = load_blast_config(root)
    tracked = tracked_files(root)
    files = parse_files(args.files, tracked)
    # Check the options and the file before anything is read from GitHub.
    build_report(item_id, files, [], 0, config, args.route, args.in_reach, args.contract_change)
    read_plan(folder / "plan.md", name, root)
    api = api or repository_api()
    items, counts = read_items(api, root, tracked)
    report = build_report(item_id, files, items, counts.skipped_untrusted, config, args.route,
                          args.in_reach, args.contract_change)
    section = render_section(report)
    # Read again after the GitHub reads, so an edit made meanwhile is kept; only the moment
    # between this read and the write is left open.
    text = read_plan(folder / "plan.md", name, root)
    reason = classify_block(text.split("\n"), PLAN_SECTION_OPENINGS, PLAN_SECTION_LINES)[1]
    if args.apply:
        write_plan(folder / "plan.md", name, replace_section(text, section))
        print(section)  # only after the write succeeded
        left_in_place_note("section", name, reason, "was added")
        print(f"Wrote the Blast radius section to {name}.")
    else:
        print(section)
        left_in_place_note("section", name, reason, "would be added")


def add_report_options(sub, owner, writes):
    sub.add_argument("--route", metavar="ROUTE", help="a route of the route table")
    sub.add_argument("--files", metavar="PATH[:N[-M]]", nargs="+", required=True,
                     help=f"the files the {owner} expects to change")
    sub.add_argument("--in-reach", metavar="NAME", nargs="+", action="extend", default=[],
                     help="irreversible failures that are in reach, by name")
    sub.add_argument("--contract-change", action="store_true",
                     help="the work changes a shared contract")
    sub.add_argument("--apply", action="store_true", help=f"write the {writes}")


def build_parser():
    parser = Parser(description="Blast radius report.")
    commands = parser.add_subparsers(dest="command", parser_class=Parser)
    sub = commands.add_parser("collisions", help="show open work that touches the same files")
    sub.add_argument("--draft", metavar="FILE", help="a text that names the files you plan to change")
    sub.add_argument("--as", dest="as_id", metavar="ID",
                     help="what the draft is: an issue number or a feature directory")
    sub.add_argument("--item", metavar="ID", help="show only overlaps that involve this item")
    block = commands.add_parser("issue-block", help="write the Blast radius block into an issue")
    block.add_argument("number", metavar="NUMBER", help="the issue number")
    add_report_options(block, "issue", "block into the issue")
    plan = commands.add_parser("plan-section",
                               help="write the Blast radius section into a feature's plan.md")
    plan.add_argument("feature_dir", metavar="FEATURE_DIR",
                      help="a feature directory such as specs/001-name")
    add_report_options(plan, "plan", "section into FEATURE_DIR/plan.md")
    check = commands.add_parser("recheck", help="warn about open work that touches the same files")
    which = check.add_mutually_exclusive_group(required=True)
    which.add_argument("--feature", metavar="FEATURE_DIR", help="a feature directory such as specs/001-name")
    which.add_argument("--issue", metavar="NUMBER", help="an issue number")
    return parser


def main(argv=None, root=ROOT, api=None):
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
        if args.command is None:
            print("Error: name a command, for example: collisions", file=sys.stderr)
            print(parser.format_usage(), file=sys.stderr, end="")
            return 1
        if args.command == "issue-block":
            issue_block(args, root, api)
        elif args.command == "plan-section":
            plan_section(args, root, api)
        elif args.command == "recheck":
            return recheck(args, root, api)
        else:
            if bool(args.draft) != bool(args.as_id):
                raise UsageError("--draft and --as must be used together")
            collisions(args, root, api)
    except UsageError as error:
        print(error_text(f"Error: {error}"), file=sys.stderr)
        return 1
    except (ReadError, WriteError) as error:
        print(error_text(f"Error: {error}"), file=sys.stderr)
        return 2
    except Exception as error:  # never show a traceback to the user
        print(error_text(f"Error: something went wrong: {error}"), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
