#!/usr/bin/env python3
"""Show where the work on this branch stands, to resume after a context reset.

    python3 scripts/work_status.py [--json]

Read-only. Prints the branch and its issue, the open pull request and its checks, the items of the
issue's "Open decisions" comment, `git status --short`, and for a Phase branch the unchecked tasks of
the feature's `tasks.md`. A missing part prints `none`. The Open decisions items come only from the
`gh` user's own marked comment and are printed as quoted data. Exit 0; 1 when `origin` and `gh` name different
repositories; 2 when Git or GitHub cannot be read.
"""

import json
from pathlib import Path
import re
import sys
from urllib.parse import quote

import blast_radius
import display_text
import open_decisions
import pr_conventions
import roadmap_issues
import start_work

UNCHECKED_TASK = re.compile(r"- \[ \] T\d+\b.*")
FAILED = {"failure", "cancelled", "timed_out", "action_required", "startup_failure", "stale"}


def read_json(what, *args):
    try:
        return json.loads(blast_radius.gh_read(what, *args))
    except blast_radius.ReadError as error:
        raise start_work.Failed(str(error)) from None
    except ValueError:
        raise start_work.Failed(f"Could not read {what}: GitHub's answer was not understood") from None


def read_issue(api, number):
    result = blast_radius.gh("api", f"{api}/issues/{number}", check=False)
    if result.returncode != 0:
        if blast_radius.NOT_FOUND.search(result.stderr):
            return None, False, ""
        raise start_work.Failed(f"Could not read #{number}: {result.stderr.strip()}")
    try:
        data = json.loads(result.stdout)
        trusted = ((data.get("user") or {}).get("login", "").endswith("[bot]")
                   or data.get("author_association") in roadmap_issues.TRUSTED_ASSOCIATIONS)
        issue = {"number": number, "title": data["title"], "state": data["state"]}
        return issue, trusted, data.get("body") or ""
    except (ValueError, KeyError, TypeError, AttributeError):
        raise start_work.Failed(f"Could not read #{number}: GitHub's answer was not "
                                "understood") from None


def check_state(runs):
    if not runs:
        return "none"
    if any(run.get("conclusion") in FAILED for run in runs):
        return "failing"
    if any(run.get("status") != "completed" for run in runs):
        return "pending"
    return "passing"


def read_pull_request(api, branch):
    head = quote(f"{api.removeprefix('repos/').split('/')[0]}:{branch}", safe="")
    output = blast_radius.gh(
        "api", "--paginate", f"{api}/pulls?state=open&head={head}&per_page=100",
        "--jq", ".[] | {number, sha: .head.sha}", check=False)
    if output.returncode != 0:
        raise start_work.Failed(f"Could not read the pull requests: {output.stderr.strip()}")
    try:
        pulls = [json.loads(line) for line in output.stdout.splitlines()]
        pull = (pulls[0]["number"], pulls[0]["sha"]) if pulls else None
    except (ValueError, KeyError, TypeError):
        raise start_work.Failed("Could not read the pull requests: GitHub's answer was not "
                                "understood") from None
    if not pull:
        return None
    number, sha = pull
    runs = blast_radius.gh(
        "api", "--paginate", f"{api}/commits/{sha}/check-runs?per_page=100",
        "--jq", ".check_runs[] | {status, conclusion}", check=False)
    if runs.returncode != 0:
        raise start_work.Failed(f"Could not read the checks: {runs.stderr.strip()}")
    try:
        states = [json.loads(line) for line in runs.stdout.splitlines()]
        return {"number": number, "checks": check_state(states)}
    except (ValueError, KeyError, TypeError, AttributeError):
        raise start_work.Failed("Could not read the checks: GitHub's answer was not "
                                "understood") from None


def read_decisions(api, number):
    """`(items or None, problem or None)`: a second marked comment is reported, not hidden."""
    found = open_decisions.marked(open_decisions.read_comments(api, number),
                                  open_decisions.current_login())
    if len(found) > 1:
        ids = ", ".join(str(c["id"]) for c in found)
        return None, f"two comments carry the marker ({ids}); run open_decisions.py show"
    return (open_decisions.items_of(found[0]) if found else None), None


def feature_of(body):
    marker = blast_radius.PHASE_MARKER.search(body)
    if marker and blast_radius.FEATURE_PATH.fullmatch(marker["feature"]):
        return marker["feature"]
    return None


def read_tasks(root, body):
    feature = feature_of(body)
    path = Path(root) / feature / "tasks.md" if feature else None
    if not path or not path.is_file():
        return None
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    return {"feature": feature, "unchecked": [line.rstrip() for line in lines
                                              if UNCHECKED_TASK.fullmatch(line.rstrip())]}


def collect(root):
    branch = start_work.git_output(root, "branch", "--show-current")
    result = start_work.git(root, "status", "--short")
    if result.returncode != 0:
        raise start_work.Failed(f"git status failed: {result.stderr.strip()}")
    status = result.stdout.splitlines()
    api = open_decisions.repository(root)
    try:
        meta = pr_conventions.parse_branch(branch)
    except pr_conventions.ConventionError:
        meta = None
    number = getattr(meta, "issue_number", None)
    issue, trusted, body = read_issue(api, number) if number else (None, False, "")
    data = {"branch": branch or None, "issue": issue,
            "pull_request": read_pull_request(api, branch) if branch else None,
            "open_decisions": None, "open_decisions_problem": None,
            "git_status": status, "tasks": None}
    if issue:
        data["open_decisions"], data["open_decisions_problem"] = read_decisions(api, number)
        if trusted and meta.work_id.startswith("phase-"):
            data["tasks"] = read_tasks(root, body)
    return data


def lines_of(data):
    issue, pull = data["issue"], data["pull_request"]
    out = [f"Branch: {data['branch'] or 'none (detached HEAD)'}",
           "Issue: none" if not issue else
           f"Issue: #{issue['number']} {display_text.quoted_line(issue['title'])} ({issue['state']})",
           "Pull request: none" if not pull else
           f"Pull request: #{pull['number']} (checks: {pull['checks']})"]
    if data["open_decisions_problem"]:
        out.append(f"Open decisions: {data['open_decisions_problem']}")
    elif data["open_decisions"]:
        out += ["Open decisions:"] + [f"> {line}" for line in data["open_decisions"]]
    else:
        out.append("Open decisions: none")
    out += ["Git status:"] + [f"  {line}" for line in data["git_status"]] \
        if data["git_status"] else ["Git status: none"]
    tasks = data["tasks"]
    if not tasks:
        out.append("Tasks: none")
    else:
        out.append(f"Unchecked tasks ({tasks['feature']}):" if tasks["unchecked"]
                   else f"Unchecked tasks ({tasks['feature']}): none")
        out += [f"  {line}" for line in tasks["unchecked"]]
    return out


def build_parser():
    parser = blast_radius.Parser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--json", action="store_true", help="print the same data as JSON")
    return parser


def main(argv=None, root=None):
    try:
        args = build_parser().parse_args(argv)
        where = Path(root) if root else Path(start_work.git_output(Path.cwd(), "rev-parse",
                                                                   "--show-toplevel"))
        data = collect(where)
    except (open_decisions.Refused, blast_radius.UsageError) as error:
        print(display_text.printable_lines(f"Refused: {error}"), file=sys.stderr)
        return 1
    except (open_decisions.Failed, start_work.Failed, OSError) as error:
        print(display_text.printable_lines(f"Error: {error}"), file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(data, indent=2))
    else:
        print(display_text.printable_lines("\n".join(lines_of(data))))
    return 0


if __name__ == "__main__":
    sys.exit(main())
