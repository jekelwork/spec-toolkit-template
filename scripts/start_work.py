#!/usr/bin/env python3
"""Start work on an issue: check the rules, then create the linked branch and a worktree.

    python3 scripts/start_work.py ISSUE [--here] [--acknowledge ID[,ID...]]

All checks come before the first change, so a refusal (exit 1) leaves nothing half done. After the
checks it fast-forwards `main`, removes the worktrees of merged pull requests when nothing would be
lost (a failure there is only a warning), creates the branch with `gh issue develop`, checks it out,
runs the collision recheck for a typed issue, and assigns you. Exit 2: Git or GitHub failed; the
message lists what was already done. See
`specs/019-lean-agent-instructions-with-enforced-rules/contracts/`.

Standard library only, besides the toolkit's own scripts.
"""

import argparse
import contextlib
import io
import json
from datetime import datetime
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from urllib.parse import urlparse
from typing import NamedTuple

import blast_radius
import bootstrap
import bootstrap_steps
import check_roadmap
import check_roadmap_dependencies as dependencies
import display_text
import pr_conventions
import roadmap_issues
import roadmap_status

PREFIXES = [work_id.upper() for work_id in pr_conventions.ISSUE_WORK_IDS]
TYPED_TITLE = re.compile(rf"({'|'.join(PREFIXES)}):[ \t]+(\S.*)")
PHASE_TITLE = re.compile(r"Phase (\d+):[ \t]*(.*)")
KINDS = ("a Phase issue (label Story), a spec-and-plan issue (label Planning), or an issue whose "
         f"title starts with {', '.join(p + ':' for p in PREFIXES)}")
# The ID of a roadmap marker, from the one format `roadmap_issues` writes.
PLANNING_MARKER = re.compile(re.escape(roadmap_issues.planning_marker("ID", "spec-plan"))
                             .replace("ID", r"(?P<id>\d{3})"))
ROADMAP_PHASE_MARKER = re.compile(re.escape(roadmap_issues.roadmap_phase_marker("ID", "KEY"))
                                  .replace("ID", r"(?P<id>\d{3})").replace("KEY", r"phase-\d+"))
PLAN_HEADING = re.compile(r" {0,3}## Plan[ \t]*")
REVIEW_LINE = re.compile(r"\*\*Critical review:\*\* (approve|request changes)[ \t]*")
APPROVAL = "**Critical review:** approve"
WRITE_ROLES = {"admin", "maintain", "write"}
EDITED_QUERY = ("query($owner: String!, $name: String!, $number: Int!) { repository(owner: $owner, "
                "name: $name) { issue(number: $number) { lastEditedAt } } }")


class Refused(Exception):
    """A rule is broken; nothing was changed (exit 1)."""


class Failed(Exception):
    """Git or GitHub failed (exit 2); `done` lists what was changed before it."""

    def __init__(self, message, progress=None):
        super().__init__(message)
        self.done = list(progress.done) if progress else []
        self.todo = list(progress.todo) if progress else []


class Progress:
    """What was changed, and the commands still to run, so a failure can say both."""

    def __init__(self, todo):
        self.done, self.todo = [], list(todo)

    def did(self, text):
        self.done.append(text)
        self.todo.pop(0)


class Issue(NamedTuple):
    number: int
    title: str
    body: str
    labels: list
    insider: bool  # opened by a bot or a repository insider (as `blast_radius.read_open_issue`)


# -- reading ------------------------------------------------------------------------------------


def git(root, *args):
    return blast_radius.run("git", *args, cwd=root)


def git_output(root, *args):
    """The output of a git read; a failure is exit 2 with nothing changed."""
    result = git(root, *args)
    if result.returncode != 0:
        raise Failed(f"git {args[0]} failed: {result.stderr.strip()}")
    return result.stdout.strip()


def read_issue(api, number):
    result = blast_radius.gh("api", f"{api}/issues/{number}", check=False)
    if result.returncode != 0:
        if blast_radius.NOT_FOUND.search(result.stderr):
            raise Refused(f"#{number} is not an issue of this repository. Give the number of "
                          f"an open issue: {KINDS}.")
        raise Failed(f"Could not read #{number}: {result.stderr.strip()}")
    try:
        data = json.loads(result.stdout)
        login = (data.get("user") or {}).get("login") or ""
        issue = Issue(
            number, data["title"], data.get("body") or "",
            [label["name"] for label in data.get("labels") or []],
            login.endswith("[bot]")
            or data.get("author_association") in roadmap_issues.TRUSTED_ASSOCIATIONS)
    except (ValueError, KeyError, TypeError, AttributeError):
        raise Failed(f"Could not read #{number}: GitHub's answer was not understood") from None
    if "pull_request" in data or data.get("state") != "open":
        raise Refused(f"#{number} is a pull request or is not open. Give the number of an open "
                      f"issue: {KINDS}.")
    return issue


def read_comments(api, number):
    result = blast_radius.gh("api", "--paginate", f"{api}/issues/{number}/comments?per_page=100",
                             "--jq", ".[] | {body, author_association, created_at, login: .user.login}", check=False)
    if result.returncode != 0:
        raise Failed(f"Could not read the comments of #{number}: {result.stderr.strip()}")
    try:
        return [json.loads(line) for line in result.stdout.splitlines()]
    except ValueError:
        raise Failed(f"Could not read the comments of #{number}: GitHub's answer was not "
                     "understood") from None


def read_roadmap(root):
    """The text of ROADMAP.md on `origin/main`: the working copy may be behind."""
    result = git(root, "show", f"{blast_radius.MAIN_REF}:ROADMAP.md")
    if result.returncode != 0:
        raise Failed(f"Could not read ROADMAP.md on {blast_radius.MAIN_REF}: "
                     f"{result.stderr.strip()}")
    return result.stdout


# -- the rules ----------------------------------------------------------------------------------


def classify(issue):
    """`(kind, roadmap ID or None)`. A planning issue comes first, so a `SPEC:` planning issue is
    never a typed issue; the label alone, or the marker alone, does not make one."""
    planning = PLANNING_MARKER.search(issue.body)
    if "Planning" in issue.labels and planning:
        if not re.match(rf"SPEC:[ \t]+{planning['id']}(?!\d)", issue.title.strip()):
            raise Refused(f"#{issue.number} is a spec-and-plan issue, so its title must start "
                          f"with `SPEC: {planning['id']}`. Fix the title, then run this again.")
        return "planning", planning["id"]
    if "Story" in issue.labels and PHASE_TITLE.match(roadmap_issues.strip_phase_title_id(issue.title)):
        marker = ROADMAP_PHASE_MARKER.search(issue.body)
        feature = blast_radius.PHASE_MARKER.search(issue.body)
        if not (marker or feature):
            raise Refused(f"#{issue.number} has the Story label but no roadmap marker; Phase "
                          "issues come from the roadmap sync.")
        roadmap_id = (marker["id"] if marker else
                      roadmap_issues.roadmap_id_for_path(feature["feature"]) if feature else None)
        return "phase", roadmap_id
    if TYPED_TITLE.fullmatch(issue.title.strip()):
        return "typed", None
    raise Refused(f"#{issue.number} is not an issue this command starts. Expected {KINDS}. "
                  "Fix the title or the label.")


def branch_name(issue, kind):
    """The branch of the issue; it must pass `pr_conventions`, like the push check does."""
    if kind == "phase":
        number, name = PHASE_TITLE.match(roadmap_issues.strip_phase_title_id(issue.title)).groups()
        stem = f"phase-{number}"
    else:
        prefix, name = TYPED_TITLE.fullmatch(issue.title.strip()).groups()
        stem = prefix.lower()
    slug = roadmap_issues.slugify(name)
    if not slug:
        raise Refused(f"The title of #{issue.number} has no letters or digits to make a branch "
                      "name from. Rename the issue, then run this again.")
    branch = f"{issue.number}-{stem}-{slug}"
    try:
        pr_conventions.validate_issue(pr_conventions.parse_branch(branch), issue.title, "OPEN")
    except pr_conventions.ConventionError as error:
        raise Refused(f"The branch name {branch} breaks the branch rules: {error}") from None
    return branch


def find_block(issue):
    """The lines of the one Blast radius block, which must be visible and well formed."""
    lines = issue.body.split("\n")
    fenced, hidden, _, _ = blast_radius.scan(lines)
    plain = [i for i, line in enumerate(lines) if not fenced[i]]
    starts = [i for i in plain if blast_radius.HEADING.fullmatch(lines[i].rstrip("\r"))]
    ends = [i for i in plain if blast_radius.PROVENANCE.fullmatch(lines[i].rstrip("\r"))]
    fix = (f"Write it with: python3 scripts/blast_radius.py issue-block {issue.number} "
           "--files <path>... --apply")
    if not starts or not ends:
        raise Refused(f"#{issue.number} has no Blast radius block (rule: typed issues carry "
                      f"one). {fix}")
    if len(starts) > 1 or len(ends) > 1:
        raise Refused(f"#{issue.number} has more than one Blast radius block, visible or hidden. "
                      f"Leave one. {fix}")
    bounds, problem = blast_radius.classify_block(lines)
    if not bounds or problem or hidden[bounds[0]] or hidden[bounds[1]]:
        raise Refused(f"The Blast radius block of #{issue.number} is not well formed or is hidden "
                      f"by an HTML comment. {fix}")
    return [line.rstrip("\r") for line in lines[bounds[0]:bounds[1] + 1]]


def has_plan(body):
    """Whether a visible `## Plan` section has visible text (not fenced away or in a comment)."""
    lines = body.split("\n")
    fenced, hidden, _, _ = blast_radius.scan(lines)
    text, inside = [], False
    for i, line in enumerate(lines):
        if hidden[i] or (fenced[i] and not inside):
            continue
        if not fenced[i] and re.match(r" {0,3}## ", line):
            inside = PLAN_HEADING.fullmatch(line.rstrip("\r")) is not None
        elif inside:
            text.append(re.sub(r"<!--.*?-->", "", line).strip())
    return any(text)


def check_blast_radius(issue, comments, repo):
    """A typed issue needs its Blast radius block; an escalated one also a plan and a review."""
    block = find_block(issue)
    if not any(line.startswith(("- Escalated: ", "- Irreversible failure in reach: "))
               for line in block):
        return
    missing = []
    if not has_plan(issue.body):
        missing.append("a `## Plan` section with text in the issue body")
    review = deciding_review(comments)
    verdict = review_verdict(review)
    if verdict != "approve":
        latest = f" (the latest says: {verdict})" if verdict else ""
        missing.append(f"a comment whose first line is `{APPROVAL}`, written by an owner, member "
                       f"or collaborator{latest}")
    if missing:
        raise Refused(f"#{issue.number} can cause an irreversible failure or changes a shared "
                      "contract, so its branch needs a plan and a review first (rule: "
                      "escalation). Missing:\n- " + "\n- ".join(missing) +
                      "\nAdd them, then run this again.")
    check_review_is_current(issue, review, repo)


def parse_time(text):
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def check_review_is_current(issue, review, repo):
    """The approval must come after the last edit of the issue, from someone who can write."""
    owner, name = repo.split("/", 1)
    result = blast_radius.gh("api", "graphql", "-f", f"query={EDITED_QUERY}", "-f", f"owner={owner}",
                             "-f", f"name={name}", "-F", f"number={issue.number}", check=False)
    try:
        edited = json.loads(result.stdout)["data"]["repository"]["issue"]["lastEditedAt"]
        stale = edited is not None and parse_time(edited) > parse_time(review["created_at"])
    except (ValueError, KeyError, TypeError):
        raise Failed(f"Could not read when #{issue.number} was last edited: "
                     f"{result.stderr.strip() or 'the answer was not understood'}") from None
    if result.returncode != 0:
        raise Failed(f"Could not read when #{issue.number} was last edited: {result.stderr.strip()}")
    if stale:
        raise Refused(f"#{issue.number} changed after the review; review it again and post a new "
                      f"`{APPROVAL}` comment.")
    login = review.get("login") or ""
    answer = blast_radius.gh("api", f"repos/{repo}/collaborators/{login}/permission", check=False)
    try:
        data = json.loads(answer.stdout)
        allowed = bool({data.get("permission"), data.get("role_name")} & WRITE_ROLES)
    except (ValueError, AttributeError):
        allowed = False
    if not login or answer.returncode != 0 or not allowed:
        raise Refused(f"The approving comment on #{issue.number} is by {login or 'an unknown user'}"
                      ", who does not have write access to this repository. A person with write "
                      "access must review it.")


def deciding_review(comments):
    """The latest review comment from an owner, member or collaborator, or None."""
    decider = None
    for comment in comments:
        if comment.get("author_association") not in roadmap_issues.TRUSTED_ASSOCIATIONS:
            continue
        first = (comment.get("body") or "").split("\n", 1)[0]
        if REVIEW_LINE.fullmatch(first.rstrip("\r")):
            decider = comment
    return decider


def review_verdict(review):
    """`approve`, `request changes` or None for the deciding review comment."""
    if review is None:
        return None
    return REVIEW_LINE.fullmatch(review["body"].split("\n", 1)[0].rstrip("\r"))[1]


def roadmap_blockers(roadmap_id, roadmap_text):
    """The IDs of the unfinished prerequisites of an entry, from `roadmap_status.py`."""
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "ROADMAP.md"
        path.write_text(roadmap_text, encoding="utf-8")
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            roadmap_status.main(["--id", roadmap_id, "--json", "--roadmap", str(path)])
    try:
        data = json.loads(output.getvalue())
    except ValueError:
        raise Failed("Could not read the roadmap status.") from None
    try:
        if data["result"] == "error":
            raise Failed("Could not read the roadmap status: " + "; ".join(data["diagnostics"]))
        return sorted(item["id"] for item in data["dependencies"] if not item["satisfied"])
    except (KeyError, TypeError):
        raise Failed("Could not read the roadmap status: the answer was not understood") from None


def roadmap_entry(roadmap_id, roadmap_text):
    """The entry `roadmap_id` of a valid ROADMAP.md on origin/main; a missing one is a refusal."""
    try:
        entries = check_roadmap.validate_roadmap_text(roadmap_text)
    except dependencies.InvalidData as error:
        raise Refused(f"ROADMAP.md on origin/main is not valid: {error}. Fix it with the "
                      "`roadmap-write` skill first.") from None
    if roadmap_id not in entries:
        raise Refused(f"Roadmap entry {roadmap_id} is not in ROADMAP.md on origin/main.")
    return entries[roadmap_id]


def check_entry(entry):
    """The roadmap entry check (the `roadmap-entry-check` skill) of a spec-and-plan issue."""
    roadmap_id = entry["id"]
    if entry["status"] != "planned":
        raise Refused(f"Roadmap entry {roadmap_id} has the status {entry['status']}; it must be "
                      "planned before its spec is written.")


def check_acknowledged(issue, kind, blockers, given, here=False):
    """Blockers stop a Phase unless `--acknowledge` names exactly the current set."""
    if kind != "phase" and given:
        raise Refused("--acknowledge applies only to Phase issues. Run it without the option.")
    if not blockers and not given:
        return
    option = (f"python3 scripts/start_work.py {issue.number}{' --here' if here else ''} "
              f"--acknowledge {','.join(blockers)}")
    if not blockers:
        raise Refused(f"#{issue.number} has no unfinished roadmap prerequisites, so "
                      "--acknowledge is not needed. Run it without the option.")
    if given is None:
        raise Refused(f"#{issue.number} depends on unfinished roadmap entries: "
                      f"{', '.join(blockers)} (rule: check roadmap dependencies before "
                      "implementing). Ask the person whether to start anyway; only if they agree, "
                      f"run: {option}")
    if sorted(given) != blockers:
        raise Refused(f"--acknowledge {','.join(sorted(given))} is not the current set of "
                      f"blockers, {', '.join(blockers)}. Ask the person again, then run: {option}")


def origin_url(root):
    return git_output(root, "remote", "get-url", "origin")


def host_of(url):
    """The host of a remote URL, https, ssh or scp form."""
    if "://" in url:
        return urlparse(url).hostname or ""
    return url.partition("@")[2].partition(":")[0] if "@" in url else url.partition(":")[0]


def check_host(root, api_url):
    """`gh` and `origin` must use the same host; an SSH alias cannot be compared and passes."""
    gh_host, origin = host_of(api_url).lower(), host_of(origin_url(root)).lower()
    alias = origin.startswith(("github-", "github.com-")) or "." not in origin
    if origin != gh_host and not alias:
        raise Refused(f"git would use the host {origin} but gh would use {gh_host}. Both must "
                      "name the same host: log gh in to the host of origin.")


def check_origin(root, repo):
    """`origin` must name the repository `gh` uses, as in bootstrap (docs/bootstrap.md)."""
    reads = bootstrap_steps.OriginReads(lambda: bootstrap.remote_defaults(root, bootstrap.run_command))
    stop = reads.stop(repo, bootstrap_steps.MISMATCH_ISSUE)
    if stop:
        raise Refused(f"{stop['title']}. {stop['text']} Try: {stop['command']}")


def check_branch_free(root, branch, worktree):
    """An existing branch or folder is reported, never overwritten."""
    taken = git(root, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}").returncode == 0
    remote = git(root, "ls-remote", "--exit-code", "--heads", "origin", branch)
    if remote.returncode not in (0, 2):
        raise Failed(f"git ls-remote failed: {remote.stderr.strip()}")
    if taken or remote.returncode == 0:
        raise Refused(f"The branch {branch} already exists. Continue on it instead of starting "
                      f"again: git worktree add {worktree or '<folder>'} {branch}  (or: git "
                      f"checkout {branch})")
    if worktree and worktree.exists():
        raise Refused(f"The folder {worktree} already exists, so no worktree is made there. Move "
                      "or remove it, or use --here.")


# -- starting -----------------------------------------------------------------------------------


def install_dependencies(path):
    result = blast_radius.run("npm", "ci", cwd=path)
    if result.returncode != 0:
        raise subprocess.SubprocessError(f"npm ci failed in {path}: {result.stderr.strip()}")


def step(result, what, progress):
    if result.returncode != 0:
        raise Failed(f"{what} failed: {result.stderr.strip()}", progress)


def linked_worktrees(root):
    """`(path, branch)` of each linked worktree that is on a branch and neither locked nor
    prunable: never the main checkout (the first entry), `root` itself, a detached or a bare one."""
    found = []
    entries = git_output(root, "worktree", "list", "--porcelain", "-z").split("\0\0")
    for position, block in enumerate(entries):
        fields = {}
        for field in block.split("\0"):
            key, _, value = field.partition(" ")
            if key:
                fields[key] = value
        path = fields.get("worktree")
        branch = fields.get("branch", "")
        if (position == 0 or not path or not branch.startswith("refs/heads/")
                or {"bare", "detached", "locked", "prunable"} & fields.keys()
                or Path(path).resolve() == root.resolve()):
            continue
        found.append((Path(path), branch.removeprefix("refs/heads/")))
    return found


def merged_state(root, path, branch, repo):
    """`(None, None, None)` without a merged pull request, else `(number, reason, tip)`: `reason`
    is None when the worktree can go, or why it stays; `tip` is the branch tip that was checked."""
    output = blast_radius.gh_read(
        "merged pull requests", "pr", "list", "--repo", repo, "--head", branch, "--state", "merged",
        "--json", "number,headRefOid")
    merged = json.loads(output)
    if not merged:
        return None, None, None
    tip = git_output(root, "rev-parse", f"refs/heads/{branch}")
    match, uncomparable = None, False
    for pull in merged:
        if tip == pull["headRefOid"]:
            match = pull
            break
        ancestor = git(root, "merge-base", "--is-ancestor", tip, pull["headRefOid"])
        if ancestor.returncode == 0:
            match = pull
            break
        uncomparable = uncomparable or ancestor.returncode != 1
    number = (match or merged[0])["number"]
    if not match:
        if uncomparable:  # the merged head was never fetched: cannot compare
            return number, "its merged head is not here, so it cannot be compared", tip
        return number, "the branch has commits that are not in the merged pull request", tip
    if git_output(path, "status", "--porcelain"):
        return number, "it has uncommitted changes", tip
    return number, None, tip


def remove_merged_worktrees(root, repo):
    """Remove the linked worktrees (and branches) whose pull request merged, when nothing would be
    lost. A failure is a warning: starting the new work goes on. Returns how many were removed."""
    try:
        candidates = linked_worktrees(root)
    except (Failed, OSError) as error:
        print(display_text.printable(f"Warning: could not list the worktrees: {error}"))
        return 0
    removed = 0
    for path, branch in candidates:
        try:
            number, reason, tip = merged_state(root, path, branch, repo)
            if number is None:
                continue
            if reason:
                print(display_text.printable(
                    f"Kept the worktree {path}: pull request #{number} merged, but {reason}."))
                continue
            # Deleting with the checked tip keeps a branch that moved in the meantime.
            for command in (("worktree", "remove", str(path)),
                            ("update-ref", "-d", f"refs/heads/{branch}", tip)):
                result = git(root, *command)
                if result.returncode != 0:
                    raise Failed(f"git {command[0]} failed: {result.stderr.strip()}")
            removed += 1
            print(display_text.printable(f"Removed the worktree {path} and its branch {branch}: "
                                         f"pull request #{number} merged."))
        except (Failed, blast_radius.ReadError, OSError, ValueError, KeyError, TypeError) as error:
            print(display_text.printable(f"Warning: could not clean up {path} ({branch}): {error}"))
    return removed


def create_branch(root, issue, branch, worktree, repo, progress, on_main, checked):
    """Fast-forward `main`, create the linked branch and check it out; returns where it is.
    `checked` is the `origin/main` commit the checks ran against."""
    if on_main:
        step(git(root, "merge", "--ff-only", blast_radius.MAIN_REF), "Updating main", progress)
        progress.did("updated main from origin/main")
        if remove_merged_worktrees(root, repo) and not worktree:
            print("The Git hooks may point at a removed checkout; run "
                  "`npx --no-install lefthook install` here.")
    step(blast_radius.gh("issue", "develop", str(issue.number), "--base", "main", "--name", branch,
                         "--repo", repo, check=False), f"gh issue develop {issue.number}", progress)
    progress.did(f"created {branch} on GitHub, linked to #{issue.number}")
    remote = f"origin/{branch}"
    step(git(root, "fetch", "origin", f"+refs/heads/{branch}:refs/remotes/{remote}"),
         f"Fetching {branch}", progress)
    base = git_output(root, "rev-parse", remote)
    if base != checked:
        print(f"Warning: origin/main moved after the checks, from {checked[:12]} to {base[:12]}; "
              f"the branch starts from {base[:12]}. Look at what changed.")
    if worktree:
        step(git(root, "worktree", "add", "--track", "-b", branch, str(worktree), remote),
             "Adding the worktree", progress)
        progress.did(f"added the worktree {worktree}")
        return worktree
    step(git(root, "checkout", "--track", "-b", branch, remote), "Checking out the branch", progress)
    progress.did(f"checked out {branch} in {root}")
    return root


def recheck(issue, where, api):
    """The collision recheck of a typed issue: overlaps are warnings, never a stop. Returns
    whether it ran."""
    try:
        code = blast_radius.recheck(argparse.Namespace(feature=None, issue=str(issue.number)),
                                    where, api)
    except blast_radius.UsageError as error:
        print(display_text.error_text(f"Warning: {error}", single_line=True))
        code = 1
    if code != 0:
        print("The collision recheck did not run; the branch was created anyway. Run it later: "
              f"python3 scripts/blast_radius.py recheck --issue {issue.number}")
    return code == 0


def start(args, root):
    here = args.here
    current = git_output(root, "branch", "--show-current")
    if not here and current != "main":
        raise Refused("Run this from the checkout that has main checked out, or add --here to use "
                      "this checkout.")
    if git_output(root, "status", "--porcelain", "--untracked-files=no"):
        raise Refused("This checkout has uncommitted changes: commit or stash them first.")
    fetched = git(root, "fetch", "origin")
    if fetched.returncode != 0:
        raise Failed(f"git fetch failed: {fetched.stderr.strip()}")

    try:
        api = blast_radius.repository_api()
    except blast_radius.ReadError as error:
        raise Failed(str(error)) from None
    repo = api.removeprefix("repos/")
    check_origin(root, repo)
    check_host(root, blast_radius.gh_read("the repository URL", "repo", "view", "--json", "url",
                                          "--jq", ".url").strip())
    issue = read_issue(api, args.issue)
    if not issue.insider:
        raise Refused(f"#{issue.number} was opened by someone outside the project. File an issue "
                      f"owned by the project that links to #{issue.number}, and start that one.")
    kind, roadmap_id = classify(issue)
    branch = branch_name(issue, kind)

    blockers, notes = [], []
    if kind == "typed":
        check_blast_radius(issue, read_comments(api, issue.number), repo)
    elif roadmap_id:
        text = read_roadmap(root)
        entry = roadmap_entry(roadmap_id, text)
        if kind == "planning":
            check_entry(entry)
        blockers = roadmap_blockers(roadmap_id, text)
    if kind == "planning":  # unfinished prerequisites do not stop specifying
        if blockers:
            notes.append(f"Warning: roadmap entry {roadmap_id} has unfinished prerequisites: "
                         f"{', '.join(blockers)}. This does not stop specifying.")
        blockers = []
    check_acknowledged(issue, kind, blockers, args.acknowledge, here)

    worktree = None if here else root.parent / f"{root.name}-{issue.number}"
    check_branch_free(root, branch, worktree)
    checked = git_output(root, "rev-parse", blast_radius.MAIN_REF)

    for note in notes:
        print(display_text.printable(note))
    number = issue.number
    on_main = current == "main"
    install = worktree is not None and (root / "package.json").exists()
    progress = Progress([
        *(["git merge --ff-only origin/main"] if on_main else []),
        f"gh issue develop {number} --base main --name {branch} --repo {repo}",
        (f"git fetch origin {branch} && git worktree add --track -b {branch} {worktree} "
         f"origin/{branch}" if worktree else
         f"git fetch origin {branch} && git checkout --track -b {branch} origin/{branch}"),
        *([f"python3 scripts/blast_radius.py recheck --issue {number}"] if kind == "typed" else []),
        f"gh issue edit {number} --add-assignee @me --repo {repo}",
        *([f"npm ci   (in {worktree})"] if install else []),
    ])
    where = create_branch(root, issue, branch, worktree, repo, progress, on_main, checked)
    if kind == "typed":
        ran = recheck(issue, where, api)
        progress.did("ran the collision recheck" if ran else "the collision recheck could not run")
    step(blast_radius.gh("issue", "edit", str(number), "--add-assignee", "@me", "--repo", repo,
                         check=False), f"Assigning #{number}", progress)
    progress.did(f"assigned #{number} to you")
    if install:
        try:
            install_dependencies(where)
        except (OSError, subprocess.SubprocessError) as error:
            raise Failed(str(error), progress) from None
        progress.did("installed the dependencies")
    print(f"Started #{issue.number} on {branch}.")
    print(f"Work in: {where}")


def acknowledged_ids(text):
    ids = {part.strip() for part in text.split(",") if part.strip()}
    if not ids:
        raise argparse.ArgumentTypeError("--acknowledge needs at least one ID, such as 901 or 901,902")
    return ids


def build_parser():
    parser = blast_radius.Parser(description=__doc__.split("\n\n")[0])
    parser.add_argument("issue", type=display_text.int_argument, metavar="ISSUE",
                        help="the number of an open issue")
    parser.add_argument("--here", action="store_true",
                        help="check the branch out in this checkout, not in a new worktree")
    parser.add_argument("--acknowledge", metavar="ID[,ID...]",
                        type=acknowledged_ids,
                        help="the exact current blockers of a Phase issue, after the person agreed")
    return parser


def main(argv=None, root=None):
    try:
        args = build_parser().parse_args(argv)
        start(args, Path(root) if root else Path(git_output(Path.cwd(), "rev-parse", "--show-toplevel")))
    except (Refused, blast_radius.UsageError) as error:
        print(display_text.printable_lines(f"Refused: {error}"), file=sys.stderr)
        return 1
    except Failed as error:
        done = "\n".join(f"- {item}" for item in error.done)
        state = f"Already done:\n{done}" if done else "Nothing was changed."
        if error.todo:
            state += "\nStill to do:\n" + "\n".join(f"- {item}" for item in error.todo)
        print(display_text.printable_lines(f"Error: {error}\n{state}"), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
