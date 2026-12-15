"""In-memory stand-in for the `gh` CLI, used by the issue-sync unit tests.

It understands only the `gh` invocations made by the issue-sync scripts, records every call,
and fails loudly on anything else so a test can never reach the real GitHub API. It also
provides a fixture ROADMAP.md with a made-up roadmap ID, so the tests never depend on live
repository data.
"""

import base64
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
from types import SimpleNamespace
from urllib.parse import unquote

OWNER, REPO = "o", "r"
API = f"repos/{OWNER}/{REPO}"

# Made-up roadmap entry (ID 900) so the tests never depend on the live ROADMAP.md.
FIXTURE_ROADMAP = """# Roadmap

## Planned Specs

### 900 — Issue Tracking (API)  [status: planned]

- **Description:** Resolvers to create and read tracked issues.
- **Outcome:** A member can manage tracked issues through the API.
- **Scope (in):** issue fields, resolvers.
- **Scope (out):** issue UI (919).
- **Depends on:** 899
- **Notes:** fixture entry.
"""


def write_fixture_repo(root):
    """Write the fixture ROADMAP.md under root; tests create their own specs/ trees."""
    root = Path(root)
    (root / "ROADMAP.md").write_text(FIXTURE_ROADMAP, encoding="utf-8")
    return root


def is_mutating(args):
    """Return True when a recorded gh call would change GitHub state."""
    args = list(args)
    if args[:1] == ["api"]:
        if "-X" in args and args[args.index("-X") + 1].upper() != "GET":
            return True
        query = next((arg for arg in args if arg.startswith("query=")), "")
        return query[len("query="):].lstrip().startswith("mutation")
    if args[:1] == ["issue"]:
        return args[1] in {"create", "edit", "close", "reopen", "develop", "delete", "comment"}
    if args[:1] == ["repo"]:
        return args[1] != "view"
    if args[:1] == ["project"]:
        return args[1] not in {"view", "field-list", "list", "item-list"}
    return True


def typed(value):
    """Convert a `gh api -F` value like gh does: integers, true/false/null become JSON types."""
    if value in ("true", "false", "null"):
        return {"true": True, "false": False, "null": None}[value]
    return int(value) if re.fullmatch(r"-?\d+", value) else value


class FakeGitHub:
    def __init__(self, issues=(), project_owner="example-org", project_number=123, login="tester",
                 project_owner_kind="organization"):
        self.issues = {}
        self.comments = {}
        self.parents = {}
        self.blockers = {}
        self.project_items = {}
        self.pull_requests = {}
        # Check runs by commit SHA: [{"name", "status", "conclusion"}].
        self.check_runs = {}
        self.branches = []
        self.calls = []
        self.fail_on = None
        # When set, called with the arguments of every call before it is answered, so a test can
        # change the state between two reads (an edit made by someone else in the meantime).
        self.before_call = None
        # When set, every call fails like a `gh` that is not logged in.
        self.unauthenticated = False
        # Branches linked to an issue (GraphQL `linkedBranches`): issue number -> branch names.
        self.linked_branches = {}
        # When set, called as (issue number, base, branch name) by `gh issue develop`, so a test
        # can create the branch in its own Git remote.
        self.on_develop = None
        # Merged pull requests by head branch, as `gh pr list --state merged` returns them:
        # branch name -> [{"number": ..., "headRefOid": ...}].
        self.merged_prs = {}
        # Role by login for `collaborators/<login>/permission` (admin, maintain, write, triage or
        # read; a login not listed is not a collaborator and answers read, like a public
        # repository does), and the host of the repository URL `gh repo view --json url` answers.
        self.permissions = {}
        self.host = "github.com"
        # Files the contents API serves: (branch, path) -> text. Anything else answers 404.
        self.files = {}
        # Raw contents API answers by (branch, path), for responses that are not a plain file.
        self.contents_payloads = {}
        # Forces the items per page of every listing when set (tests lower it to span pages).
        # Left None, the size follows the request's `per_page` like GitHub: 30 by default, max 100.
        self.page_size = None
        # Remaining requests per `gh api rate_limit` resource (`core`, `graphql`).
        self.rate_limit = {"core": 5000, "graphql": 5000}
        self.project_owner = project_owner
        self.project_number = project_number
        self.project_owner_kind = project_owner_kind
        self.login = login
        self.has_roadmap_order = True
        # GitHub's built-in "Auto-add sub-issues to project" workflow, on for new boards.
        self.auto_add_sub_issues = False
        self.pending_auto_adds = set()
        self.hidden_items = set()
        names = ("Backlog", "Planned", "In progress", "In review", "Done")
        self.option_ids = {name: f"opt-{name}" for name in names}
        self._check = True
        for issue in issues:
            self.add_issue(**issue)

    # -- state helpers -------------------------------------------------------------
    def add_issue(self, number, body, title="Issue", state="open", state_reason=None,
                  parent=None, assignees=(), label=None, status=None, in_project=False,
                  labels=None, author="tester", author_association="OWNER"):
        labels = list(labels) if labels is not None else ([label] if label else [])
        self.issues[number] = {
            "number": number,
            "id": number * 1000,
            "node_id": f"I_{number}",
            "title": title,
            "body": body,  # None is an issue without a description (JSON null)
            "state": state,
            "state_reason": state_reason,
            "assignees": list(assignees),
            "label": labels[0] if labels else None,
            "labels": labels,
            "author": author,
            "author_association": author_association,
        }
        self.comments.setdefault(number, [])
        if parent is not None:
            self.parents[number] = parent
        if in_project or status is not None:
            self.project_items[number] = {"id": f"PVTI_{number}", "status": status, "order": None}
        return self.issues[number]

    def add_comment(self, number, body, author_association="OWNER", login="reviewer",
                    created_at="2026-01-01T00:00:00Z"):
        """A comment with its author and time, as the comments API returns it."""
        self.comments.setdefault(number, []).append(
            {"body": body, "author_association": author_association,
             "user": {"login": login}, "created_at": created_at})

    def add_pull_request(self, number, title, body="", head_ref="topic", head_repo=None,
                         author_association="OWNER", author="tester", head_sha=None, files=(),
                         changed_files=None, base_ref="main"):
        """A pull request. `files` are the entries `pulls/<n>/files` lists (`filename`, `status`,
        `patch`, ...); `changed_files` is what `pulls/<n>` says (default: how many `files`)."""
        self.pull_requests[number] = {
            "number": number,
            "title": title,
            "body": body,
            "head": {"ref": head_ref, "repo": {"full_name": head_repo or f"{OWNER}/{REPO}"},
                     "sha": head_sha or f"{number:040x}"},
            "author_association": author_association,
            "user": {"login": author},
            "files": list(files),
            "changed_files": changed_files,
            "base_ref": base_ref,
        }

    @staticmethod
    def raw_issue(issue):
        """The issue as the REST API returns it: nested user, label and assignee objects."""
        return {
            "number": issue["number"],
            "id": issue["id"],
            "node_id": issue["node_id"],
            "title": issue["title"],
            "body": issue["body"],
            "state": issue["state"],
            "state_reason": issue["state_reason"],
            "user": {"login": issue["author"]},
            "author_association": issue["author_association"],
            "assignees": [{"login": login} for login in issue["assignees"]],
            "labels": [{"name": name} for name in issue["labels"]],
        }

    @staticmethod
    def raw_pull_request(pr):
        """A pull request as the `/issues` listing returns it: an issue with a `pull_request` key."""
        return {
            "number": pr["number"],
            "id": pr["number"] * 1000 + 1,
            "node_id": f"PR_{pr['number']}",
            "title": pr["title"],
            "body": pr["body"],
            "state": "open",
            "state_reason": None,
            "user": pr["user"],
            "author_association": pr["author_association"],
            "assignees": [],
            "labels": [],
            "pull_request": {"url": f"https://api.github.com/{API}/pulls/{pr['number']}"},
        }

    def by_id(self, issue_id):
        return next(issue for issue in self.issues.values() if issue["id"] == int(issue_id))

    def mutations(self):
        return [call for call in self.calls if is_mutating(call)]

    def created(self):
        return [call for call in self.calls if call[:2] == ("issue", "create")]

    # -- gh entry point ------------------------------------------------------------
    def __call__(self, *args, check=True):
        self.calls.append(tuple(args))
        if self.before_call:
            self.before_call(args)
        if self.unauthenticated:
            # Like gh: exit 4 and no "gh:" prefix.
            return self._result(4, stderr="To get started with GitHub CLI, please run:  "
                                          "gh auth login", check=check, args=args)
        if self.fail_on and self.fail_on(args):
            return self._result(1, stderr="simulated failure", check=check, args=args)
        self._check = check
        handler = self._dispatch(list(args))
        if handler is None:
            raise AssertionError(f"Unexpected gh call: {args}")
        return handler

    def _request_page_size(self, args):
        """Items per page for this request: the `page_size` override, else GitHub's rule
        (`per_page` from the endpoint's query string, default 30, capped at 100). Only the
        endpoint path counts, not a `--jq` filter or a field value that happens to contain it."""
        if self.page_size is not None:
            return self.page_size
        path = next((arg for arg in args[1:] if arg.startswith("repos/")), "")
        match = re.search(r"[?&]per_page=(\d+)", path)
        if match:
            return max(1, min(int(match.group(1)), 100))
        return 30

    def _requested_page(self, args):
        """The `page=N` of the endpoint, or None."""
        path = next((arg for arg in args[1:] if arg.startswith("repos/")), "")
        match = re.search(r"[?&]page=(\d+)", path)
        return int(match.group(1)) if match else None

    def _emit(self, args, data, listing=False):
        """Print `data` like `gh api` does, running a `--jq` filter through the real jq.

        `listing` marks a collection endpoint. GitHub returns one page of at most `per_page`
        items per request (30 by default, 100 at most; see `_request_page_size`), so a listing
        read without `--paginate` would be silently truncated in production; the fake fails
        loudly instead. With `--paginate`, gh runs a `--jq` filter
        once per page and concatenates the outputs; `--slurp` wraps all pages in one more array.
        Like gh, strings come out raw and other values as compact JSON.
        """
        jq = self._option(args, "--jq")
        paginate = "--paginate" in args
        if "--slurp" in args and not paginate:
            raise AssertionError(f"gh: `--paginate` required when passing `--slurp`: {args}")
        if "--slurp" in args and jq is not None:
            raise AssertionError(
                f"gh: the `--slurp` option is not supported with `--jq` or `--template`: {args}")
        size = self._request_page_size(args) if listing else None
        # A request for one page (`page=N` in the endpoint) is not a truncated listing: it asks
        # for that page.
        page = self._requested_page(args) if listing and not paginate else None
        if listing and not paginate and page is None:
            raise AssertionError(
                f"Listing read without `--paginate` (GitHub returns one page of at most "
                f"{size} items): {args}")
        if listing:
            pages = [data[start:start + size] for start in range(0, len(data), size)] or [[]]
            if page is not None:
                pages = [pages[page - 1] if page <= len(pages) else []]
        else:
            pages = [data]
        documents = [pages] if "--slurp" in args else pages
        if jq is None:
            return self._result(stdout="".join(json.dumps(doc) + "\n" for doc in documents))
        binary = shutil.which("jq")
        if binary is None:
            raise AssertionError("fake_github needs the `jq` binary to apply --jq filters")
        out = ""
        for doc in documents:
            run = subprocess.run([binary, "-c", "-r", jq], input=json.dumps(doc), capture_output=True,
                                 text=True, check=False)
            if run.returncode == 3:
                # A filter that does not compile is a bug in the caller, not a failed request.
                raise AssertionError(f"jq filter does not compile: {jq!r}: {run.stderr.strip()}")
            if run.returncode != 0:
                return self._result(1, stderr=f"jq failed: {run.stderr}", args=args,
                                    check=self._check)
            out += run.stdout
        return self._result(stdout=out)

    def _result(self, returncode=0, stdout="", stderr="", check=True, args=()):
        if check and returncode != 0:
            sys.exit(f"gh {' '.join(args)} failed: {stderr}")
        return SimpleNamespace(returncode=returncode, stdout=stdout, stderr=stderr)

    def _option(self, args, flag):
        return args[args.index(flag) + 1] if flag in args else None

    def _options(self, args, flag):
        return [args[index + 1] for index, arg in enumerate(args) if arg == flag]

    def _fields(self, args):
        fields = {}
        for index, arg in enumerate(args):
            if arg in ("-f", "-F"):
                key, _, value = args[index + 1].partition("=")
                if arg == "-F" and value.startswith("@"):  # gh reads the file as a string
                    fields[key] = Path(value[1:]).read_bytes().decode("utf-8")
                else:
                    fields[key] = typed(value) if arg == "-F" else value
        return fields

    def _dispatch(self, args):
        if args[0] == "api":
            return self._api(args)
        if args[:2] == ["repo", "view"]:
            # Only the two full forms the scripts use; a dropped flag fails the call.
            if args[2:] == ["--json", "url", "--jq", ".url"]:
                return self._result(stdout=f"https://{self.host}/{OWNER}/{REPO}\n")
            if args[2:] == ["--json", "nameWithOwner", "--jq", ".nameWithOwner"]:
                return self._result(stdout=f"{OWNER}/{REPO}\n")
            raise AssertionError(f"Unexpected gh repo view call: {args}")
        if args[:2] == ["issue", "create"]:
            number = max(self.issues, default=0) + 1
            body = Path(self._option(args, "--body-file")).read_text(encoding="utf-8")
            self.add_issue(number, body, title=self._option(args, "--title"),
                           labels=self._options(args, "--label"))
            return self._result(stdout=f"https://github.com/{OWNER}/{REPO}/issues/{number}\n")
        if args[:2] == ["issue", "edit"]:
            issue = self.issues[int(args[2])]
            if "--add-assignee" in args:
                issue["assignees"].append(self._option(args, "--add-assignee"))
            for name in self._options(args, "--add-label"):
                if name not in issue["labels"]:
                    issue["labels"].append(name)
                    issue["label"] = issue["labels"][0]
            for name in self._options(args, "--remove-label"):
                if name in issue["labels"]:
                    issue["labels"].remove(name)
                    issue["label"] = issue["labels"][0] if issue["labels"] else None
            return self._result(stdout="")
        if args[:2] == ["issue", "develop"]:
            number, name = int(args[2]), self._option(args, "--name")
            self.linked_branches.setdefault(number, []).append(name)
            self.branches.append(name)
            if self.on_develop:
                self.on_develop(number, self._option(args, "--base"), name)
            return self._result(stdout=f"github.com/{OWNER}/{REPO}/tree/{name}\n")
        if args[:2] == ["pr", "list"]:
            if (self._option(args, "--state") != "merged"
                    or self._option(args, "--json") != "number,headRefOid"):
                raise AssertionError(f"Unexpected gh pr list call: {args}")
            head = self._option(args, "--head")
            return self._result(stdout=json.dumps(self.merged_prs.get(head, [])))
        if args[:2] == ["issue", "reopen"]:
            issue = self.issues[int(args[2])]
            issue["state"] = "open"
            issue["state_reason"] = None
            return self._result(stdout="")
        if args[:1] == ["project"]:
            # gh checks token scopes client-side for every `gh project` subcommand.
            return self._result(
                1,
                stderr="error: your authentication token is missing required scopes "
                       "[read:org read:discussion]",
                check=self._check, args=args,
            )
        return None

    def _project_lookup(self, query, fields):
        """Answer the per-owner-type projectV2 lookup like GitHub does (never a combined one)."""
        if "user(login" in query and "organization(login" in query:
            return self._result(1, stderr="combined owner lookup needs read:org", check=self._check)
        kind = "user" if "user(login" in query else "organization"
        found = (
            kind == self.project_owner_kind
            and fields["owner"].lower() == self.project_owner.lower()
            and int(fields["number"]) == self.project_number
        )
        if not found:
            body = {"data": {kind: None}, "errors": [{"type": "NOT_FOUND", "path": [kind]}]}
            return self._result(1, stdout=json.dumps(body), stderr="not found", check=False)
        options = [{"id": option_id, "name": name} for name, option_id in self.option_ids.items()]
        nodes = [{"id": "PVTSSF_status", "name": "Status", "options": options}]
        if self.has_roadmap_order:
            nodes.append({"id": "PVTF_order", "name": "Roadmap order"})
        project = {"id": "PVT_project", "fields": {"nodes": nodes}}
        return self._result(stdout=json.dumps({"data": {kind: {"projectV2": project}}}))

    def _api(self, args):
        method = self._option(args, "-X") or "GET"
        path = next(arg for arg in args[1:]
                    if arg.startswith(("repos/", "user", "graphql", "rate_limit")))
        fields = self._fields(args)
        if path == "user":
            return self._emit(args, {"login": self.login})
        if path == "rate_limit":
            resources = {name: {"limit": 5000, "remaining": remaining, "used": 5000 - remaining}
                         for name, remaining in self.rate_limit.items()}
            return self._emit(args, {"resources": resources})
        if path == "graphql":
            query = fields.get("query", "")
            # `-f` always sends a string and `-F` a number for digits, so an `Int!` variable
            # given with `-f` is refused, as GitHub does.
            for name, value in fields.items():
                if f"${name}: Int!" in query and not isinstance(value, int):
                    body = {"errors": [{"message": f"Variable ${name} of type Int! was provided "
                                                   "invalid value"}]}
                    return self._result(1, stdout=json.dumps(body),
                                        stderr=f"gh: Variable ${name} of type Int! was provided "
                                               "invalid value", check=self._check, args=args)
            repository = "repository(owner:" in query
            if repository and "owner" in fields and (fields["owner"], fields.get(
                    "name", fields.get("repo"))) != (OWNER, REPO):
                message = (f"Could not resolve to a Repository with the name "
                           f"'{fields['owner']}/{fields.get('name', fields.get('repo'))}'.")
                body = {"data": {"repository": None},
                        "errors": [{"type": "NOT_FOUND", "path": ["repository"],
                                    "message": message}]}
                return self._result(1, stdout=json.dumps(body), stderr=f"gh: {message}",
                                    check=self._check, args=args)
            if "lastEditedAt" in query:
                edited = self.issues[int(fields["number"])].get("last_edited_at")
                issue = {"lastEditedAt": edited}
                return self._result(stdout=json.dumps({"data": {"repository": {"issue": issue}}}))
            if "addProjectV2ItemById" in query:
                assert fields["projectId"] == "PVT_project"
                number = int(fields["contentId"].rsplit("_", 1)[1])
                if number in self.project_items:
                    # GitHub refuses a second add (for example after its built-in "Auto-add
                    # sub-issues to project" workflow already added the issue).
                    message = "Content already exists in this project"
                    body = {"data": {"addProjectV2ItemById": None},
                            "errors": [{"type": "UNPROCESSABLE", "message": message}]}
                    return self._result(1, stdout=json.dumps(body),
                                        stderr=f"gh: {message}", args=args, check=self._check)
                item = self.project_items.setdefault(
                    number, {"id": f"PVTI_{number}", "status": None, "order": None}
                )
                if self.auto_add_sub_issues:
                    # GitHub adds the sub-issues a moment later, after the sync's own lookup.
                    self.pending_auto_adds.update(
                        child for child, parent in self.parents.items() if parent == number
                    )
                return self._result(stdout=json.dumps(
                    {"data": {"addProjectV2ItemById": {"item": {"id": item["id"]}}}}))
            if "deleteProjectV2Item" in query:
                assert fields["projectId"] == "PVT_project"
                item_id = fields["itemId"]
                number = next(n for n, i in self.project_items.items() if i["id"] == item_id)
                del self.project_items[number]
                return self._result(stdout=json.dumps(
                    {"data": {"deleteProjectV2Item": {"deletedItemId": item_id}}}))
            if "projectV2(number" in query:
                return self._project_lookup(query, fields)
            if "linkedBranches" in query:
                names = self.linked_branches.get(int(fields["number"]), [])
                # A branch that was deleted shows up as a node with no `ref` (name None).
                nodes = [{"ref": {"name": name} if name else None} for name in names]
                issue = {"linkedBranches": {"nodes": nodes}}
                return self._result(stdout=json.dumps({"data": {"repository": {"issue": issue}}}))
            if "issue(number: $number) { id }" in query:
                number = int(fields["number"])
                if number not in self.issues:
                    body = {"data": {"repository": {"issue": None}},
                            "errors": [{"type": "NOT_FOUND", "path": ["repository", "issue"]}]}
                    return self._result(1, stdout=json.dumps(body), stderr="not found", check=False)
                return self._result(stdout=json.dumps(
                    {"data": {"repository": {"issue": {"id": f"I_{number}"}}}}))
            if "singleSelectOptionId" in query:
                item_id = fields["itemId"]
                if not isinstance(fields["optionId"], str):
                    body = {"errors": [{"message": "Variable $optionId of type String! was "
                                                   "provided invalid value"}]}
                    return self._result(1, stdout=json.dumps(body), check=False)
                item = next(item for item in self.project_items.values() if item["id"] == item_id)
                item["status"] = next(
                    name for name, option_id in self.option_ids.items()
                    if option_id == fields["optionId"]
                )
                return self._result(stdout='{"data":{"updateProjectV2ItemFieldValue":'
                                    '{"projectV2Item":{"id":"' + item_id + '"}}}}')
            if query.lstrip().startswith("mutation"):
                item_id = fields["itemId"]
                item = next(item for item in self.project_items.values() if item["id"] == item_id)
                item["order"] = float(fields["value"])
                return self._result(stdout='{"data":{"updateProjectV2ItemFieldValue":'
                                    '{"projectV2Item":{"id":"' + item_id + '"}}}}')
            number = int(fields["number"])
            nodes = []
            if number in self.pending_auto_adds:
                self.pending_auto_adds.discard(number)
                # GitHub keeps an item that is already on the board.
                if number not in self.project_items:
                    self.project_items[number] = {
                        "id": f"PVTI_{number}", "status": None, "order": None,
                    }
                    self.hidden_items.add(number)
            if number in self.hidden_items:
                self.hidden_items.discard(number)  # this one read still sees nothing
            elif number in self.project_items:
                item = self.project_items[number]
                status = {"name": item["status"]} if item["status"] else None
                order = {"number": item["order"]} if item["order"] is not None else None
                nodes.append({
                    "id": item["id"],
                    "project": {
                        "number": self.project_number,
                        "owner": {"login": self.project_owner},
                    },
                    "status": status,
                    "order": order,
                })
            data = {"data": {"repository": {"issue": {"projectItems": {"nodes": nodes}}}}}
            return self._result(stdout=json.dumps(data))
        if re.match(rf"{API}/branches\?", path):
            branches = [{"name": name} for name in self.branches]
            return self._emit(args, branches, listing=True)
        runs = re.match(rf"{API}/commits/([^/]+)/check-runs\?", path)
        if runs:
            return self._emit(args, {"check_runs": self.check_runs.get(runs.group(1), [])})
        if re.match(rf"{API}/pulls\?state=open", path):
            head = re.search(r"[?&]head=([^&]+)", path)
            wanted = unquote(head.group(1)).split(":", 1)[-1] if head else None
            pulls = [{key: pr[key] for key in ("number", "title", "body", "head",
                                               "author_association", "user")}
                     for pr in self.pull_requests.values()
                     if wanted is None or pr["head"]["ref"] == wanted]
            if "sort=updated" in path and "direction=desc" in path:
                pulls.sort(key=lambda pull: pull["number"], reverse=True)  # stands in for "most recently updated first"
            return self._emit(args, pulls, listing=True)
        pull = re.match(rf"{API}/pulls/(\d+)(/files)?(\?.*)?$", path)
        if pull and method == "GET":
            pr = self.pull_requests.get(int(pull.group(1)))
            if pr is None:
                return self._result(1, stderr="gh: Not Found (HTTP 404)", args=args,
                                    check=self._check)
            if pull.group(2):
                return self._emit(args, pr["files"], listing=True)
            changed = pr["changed_files"] if pr["changed_files"] is not None else len(pr["files"])
            # `comments` counts the issue comments; a test can override it with a `comments` key.
            counted = len([c for c in self.comments.get(pr["number"], []) if c is not None])
            return self._emit(args, {"number": pr["number"], "title": pr["title"],
                                     "comments": pr.get("comments", counted),
                                     "body": pr["body"], "state": "open", "head": pr["head"],
                                     "base": {"ref": pr.get("base_ref", "main")},
                                     "user": pr["user"],
                                     "author_association": pr["author_association"],
                                     "changed_files": changed})
        contents = re.match(rf"{API}/contents/(.+)\?ref=(.+)$", path)
        if contents:
            key = (unquote(contents.group(2)), unquote(contents.group(1)))
            if key in self.contents_payloads:
                return self._emit(args, self.contents_payloads[key])
            text = self.files.get(key)
            if text is None:
                return self._result(1, stderr="gh: Not Found (HTTP 404)", args=args,
                                    check=self._check)
            encoded = base64.b64encode(text.encode("utf-8")).decode("ascii")
            return self._emit(args, {"type": "file", "encoding": "base64", "content": encoded})
        if path.startswith((f"{API}/issues?state=all", f"{API}/issues?state=open")):
            # The real endpoint lists pull requests too, marked by a `pull_request` key.
            only_open = path.startswith(f"{API}/issues?state=open")
            listing = [self.raw_issue(issue) for issue in self.issues.values()
                       if issue["state"] == "open" or not only_open]
            listing += [self.raw_pull_request(pr) for pr in self.pull_requests.values()]
            listing.sort(key=lambda item: item["number"])
            return self._emit(args, listing, listing=True)
        permission = re.match(rf"{API}/collaborators/([^/]+)/permission$", path)
        if permission:
            role = self.permissions.get(permission.group(1), "read")
            # `permission` is the legacy four-level value; `role_name` is the role itself.
            legacy = {"maintain": "write", "triage": "read"}.get(role, role)
            return self._emit(args, {"permission": legacy, "role_name": role})
        comment_path = re.match(rf"{API}/issues/comments/(\d+)$", path)
        if comment_path and method in ("PATCH", "DELETE"):
            number, index = divmod(int(comment_path.group(1)), 1000)
            comments = self.comments.get(number, [])
            if not 1 <= index <= len(comments) or comments[index - 1] is None:
                return self._result(1, stderr="gh: Not Found (HTTP 404)", args=args,
                                    check=self._check)
            if method == "DELETE":
                comments[index - 1] = None
                return self._result(stdout="")
            comment = comments[index - 1]
            if not isinstance(comment, dict):
                comment = comments[index - 1] = {"body": comment}
            comment["body"] = fields["body"]
            return self._emit(args, {"id": int(comment_path.group(1)), "body": fields["body"]})
        match = re.match(rf"{API}/issues/(\d+)(/.*)?$", path)
        if not match:
            return None
        number = int(match.group(1))
        # Route sub-paths (`/parent`, `/comments`, ...) without their query string, so
        # `?per_page=100` does not change the route. A bare `/issues/N?...` still fails above.
        rest = (match.group(2) or "").split("?", 1)[0]
        if rest == "/parent":
            if number in self.parents:
                return self._emit(args, self.raw_issue(self.issues[self.parents[number]]))
            # Like gh: the message on stderr, the error body on stdout.
            return self._result(1, stdout=json.dumps({"message": "No parent issue found",
                                                      "status": "404"}),
                                stderr="gh: No parent issue found (HTTP 404)", check=False)
        if rest == "/sub_issues" and method == "POST":
            child = self.by_id(fields["sub_issue_id"])
            if child["number"] in self.parents and fields.get("replace_parent") is not True:
                return self._result(1, stderr="already has a parent (HTTP 422)", args=args,
                                    check=self._check)
            self.parents[child["number"]] = number
            if self.auto_add_sub_issues and number in self.project_items:
                self.pending_auto_adds.add(child["number"])
            return self._emit(args, self.raw_issue(self.issues[number]))
        if rest == "/dependencies/blocked_by":
            if method == "POST":
                blocker = self.by_id(fields["issue_id"])["number"]
                self.blockers.setdefault(number, set()).add(blocker)
                return self._emit(args, self.raw_issue(self.issues[number]))
            blockers = [self.raw_issue(self.issues[n]) if n in self.issues else {"number": n}
                        for n in sorted(self.blockers.get(number, ()))]
            return self._emit(args, blockers, listing=True)
        if rest.startswith("/dependencies/blocked_by/") and method == "DELETE":
            self.blockers.get(number, set()).discard(self.by_id(rest.rsplit("/", 1)[1])["number"])
            return self._result(stdout="")
        if rest.startswith("/comments") and method == "GET":
            # A deleted comment leaves a None, so the ids of the others stay the same.
            comments = [{"id": number * 1000 + index + 1,
                         **(comment if isinstance(comment, dict) else {"body": comment})}
                        for index, comment in enumerate(self.comments.get(number, []))
                        if comment is not None]
            return self._emit(args, comments, listing=True)
        if rest == "/comments" and method == "POST":
            self.add_comment(number, fields["body"], login=self.login)
            return self._emit(args, {"id": number * 1000 + len(self.comments[number]),
                                     "body": fields["body"]})
        if rest == "" and method == "GET":
            if number not in self.issues and number in self.pull_requests:
                return self._emit(args, self.raw_pull_request(self.pull_requests[number]))
            if number not in self.issues:
                return self._result(1, stderr="gh: Not Found (HTTP 404)", args=args,
                                    check=self._check)
            return self._emit(args, self.raw_issue(self.issues[number]))
        if rest == "" and method == "PATCH":
            issue = self.issues[number]
            for key in ("title", "body", "state", "state_reason"):
                if key in fields:
                    issue[key] = fields[key]
            if fields.get("state") == "open":
                issue["state_reason"] = None
            return self._emit(args, self.raw_issue(issue))
        return None
