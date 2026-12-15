import ast
import contextlib
import copy
import io
import json
import re
import shlex
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import bootstrap  # noqa: E402
import bootstrap_github  # noqa: E402
from display_text_testing import raw_unsafe  # noqa: E402

REPO = "acme/widgets"
CONTEXT = """\
[project]
name = "widgets"
description = "Widgets"

[github_project]
owner = "acme"
number = 3

[review]
required_approvals = {approvals}
"""


# The workflows a brand-new board returns, as recorded: every one starts enabled, and
# "Auto-add to project" is not in the list.
PILOT_WORKFLOWS = (
    "Auto-add sub-issues to project", "Auto-close issue", "Item added to project",
    "Item closed", "Pull request linked to issue", "Pull request merged",
)


def rest_methods(argv):
    """Every HTTP method a `gh api` argv names, in any spelling (-X, -XPOST, --method[=])."""
    methods = []
    for index, arg in enumerate(argv):
        if arg in ("-X", "--method"):
            methods.append(argv[index + 1] if index + 1 < len(argv) else "")
        elif arg.startswith("--method="):
            methods.append(arg[len("--method="):])
        elif arg.startswith("-X"):
            methods.append(arg[2:])
    return methods


def has_input(argv):
    """True when a `gh api` argv sends a body file (--input f or --input=f)."""
    return any(arg == "--input" or arg.startswith("--input=") for arg in argv)


def has_field(argv):
    """True when a `gh api` argv sends fields (-f/-F, attached -fa=b, --field[=], --raw-field[=])."""
    return any(arg in ("-f", "-F", "--field", "--raw-field")
               or arg.startswith(("--field=", "--raw-field="))
               or (arg[:2] in ("-f", "-F") and not arg.startswith("--"))
               for arg in argv)


def is_mutation(body):
    """True for a GraphQL body with a mutation; an unreadable body counts as one."""
    return not isinstance(body, dict) or "mutation" in str(body.get("query", ""))


class FakeGitHub:
    """Stands in for gh: keeps repository state, records every call, applies writes to the state."""

    def __init__(self, owner_type="Organization", board=True, status_options=None):
        self.calls = []
        self.writes = []
        self.labels = {}
        self.owner_type = owner_type
        self.owner_type_error = False  # True: `gh api users/<owner>` fails
        self.secrets = []
        self.variables = []
        self.rulesets = []
        self.forbid_ruleset_writes = False
        self.fork_approval = "all_external_contributors"
        self.fork_approval_error = None
        self.private = False
        self.org_rulesets = [{"id": 99, "name": bootstrap_github.RULESET_NAME,
                              "source_type": "Organization", "source": "acme", "rules": []}]
        self.org_secrets = []
        self.org_variables = []
        self.org_error = False
        self.fail_mutation = None
        self.cwds = {}
        self.next_option = 0
        self.workflows = [{"name": name, "enabled": True}
                          for name in (*PILOT_WORKFLOWS, "Auto-add to project")]
        self.workflow_error = None
        self.workflow_raw = None
        self.workflow_requests = []
        self.next_database_id = 100
        self.area_log = []  # the plan area of every write, in call order
        self.views_missing = False  # True: the board reply has no `views` at all
        self.board_reads = 0  # how many times the board (fields and views) was read
        self.view_events = []  # ("create", name) and ("delete", name), in call order
        self.view_requests = []  # (path, body) of every REST view create, in order
        self.deleted_views = []  # the id of every view deleted through GraphQL
        self.view_create_error = None  # a message that makes every view create fail ...
        self.view_create_only = None  # ... or only the create of the view with this name
        self.board = None
        if board:
            options = status_options
            if options is None:
                options = ["Todo", "In Progress", "Done"]
            self.board = {
                "id": "PVT_1",
                "url": "https://github.com/orgs/acme/projects/3",
                "repositories": [],
                "fields": [
                    {"id": "F_TITLE", "databaseId": self.database_id(), "name": "Title",
                     "dataType": "TITLE"},
                    {
                        "id": "F_STATUS",
                        "databaseId": self.database_id(),
                        "name": "Status",
                        "dataType": "SINGLE_SELECT",
                        "options": [self.option(name) for name in options],
                    },
                ],
                # The toolkit's views, Epics first: a board whose views are all set up, so the
                # tests that do not look at views see no `Views` change. A test about views
                # replaces this list (a fresh board has only the module's `default_view`).
                "views": [self.view("Epics", "BOARD_LAYOUT", "label:Epic", sorts=1, vertical=1),
                          self.view("Phases", "TABLE_LAYOUT", "label:Story", groups=1)],
            }

    def option(self, name, color="GRAY", description=""):
        self.next_option += 1
        return {"id": f"opt{self.next_option}", "name": name, "color": color,
                "description": description}

    def database_id(self):
        self.next_database_id += 1
        return self.next_database_id

    @staticmethod
    def view(name, layout="TABLE_LAYOUT", filter=None, sorts=0, groups=0, vertical=0):
        """A view as the board query returns it (the counts stand for the three field lists)."""
        return {"id": f"V_{name}", "name": name, "layout": layout, "filter": filter,
                "sortByFields": {"totalCount": sorts}, "groupByFields": {"totalCount": groups},
                "verticalGroupByFields": {"totalCount": vertical}}

    def add_builtin_fields(self):
        """The built-in fields a board has besides Status and Roadmap order."""
        for name in ("Assignees", "Sub-issues progress", "Parent issue", "Linked pull requests"):
            self.board["fields"].append({"id": f"F_{name}", "databaseId": self.database_id(),
                                         "name": name, "dataType": "OTHER"})

    def field_id(self, name):
        return next(f["databaseId"] for f in self.board["fields"] if f["name"] == name)

    def find_label(self, name):
        return next((key for key in self.labels if key.casefold() == name.casefold()), None)

    @staticmethod
    def body(argv):
        if "--input" in argv:
            return json.loads(Path(argv[argv.index("--input") + 1]).read_text())
        return None

    @staticmethod
    def is_write(argv, body):
        if argv[:3] in (["gh", "label", "create"], ["gh", "label", "edit"]):
            return True
        if argv[:3] == ["gh", "api", "graphql"]:
            return is_mutation(body)
        if argv[:2] != ["gh", "api"]:
            return False
        if has_input(argv):
            return True  # a REST body makes the call a POST without -X
        methods = rest_methods(argv)
        if any(method.upper() != "GET" for method in methods):
            return True
        return has_field(argv) and not methods  # fields make gh api a POST unless GET is explicit

    @staticmethod
    def write_area(argv, body):
        """The plan area (apply order) a write belongs to."""
        if argv[:2] == ["gh", "label"]:
            return "Labels"
        if argv[:3] == ["gh", "api", "graphql"]:
            return "Views" if "deleteProjectV2View" in body["query"] else "Board"
        path = next(arg for arg in argv[2:] if arg.startswith(("repos/", "users/", "orgs/")))
        if "/views" in path:
            return "Views"
        return "Actions" if "fork-pr-contributor-approval" in path else "Ruleset"

    def __call__(self, argv, cwd=None):
        argv = list(argv)
        body = self.body(argv)  # read before the temp file disappears
        self.calls.append(argv)
        self.cwds[tuple(argv[:3])] = cwd
        if self.is_write(argv, body):
            self.writes.append(argv)
            self.area_log.append(self.write_area(argv, body))
        if argv[:3] == ["gh", "repo", "view"]:
            return json.dumps({"nameWithOwner": REPO})
        if argv[:3] == ["gh", "label", "list"]:
            return json.dumps([{"name": n, "color": c, "description": d}
                               for n, (c, d) in self.labels.items()])
        if argv[:3] == ["gh", "label", "create"]:
            if self.find_label(argv[3]):
                raise bootstrap.CommandError("label already exists (HTTP 422)")
            self.labels[argv[3]] = (argv[argv.index("--color") + 1],
                                    argv[argv.index("--description") + 1])
            return ""
        if argv[:3] == ["gh", "label", "edit"]:
            key = self.find_label(argv[3])
            del self.labels[key]
            name = argv[argv.index("--name") + 1] if "--name" in argv else key
            self.labels[name] = (argv[argv.index("--color") + 1],
                                 argv[argv.index("--description") + 1])
            return ""
        if argv[:3] == ["gh", "secret", "list"]:
            return json.dumps([{"name": name} for name in self.secrets])
        if argv[:3] == ["gh", "variable", "list"]:
            return json.dumps([{"name": name} for name in self.variables])
        if argv[:3] == ["gh", "api", "graphql"]:
            return self.graphql(body["query"], body["variables"])
        if argv[:2] == ["gh", "api"]:
            return self.rest(argv, body)
        raise AssertionError(f"unexpected command {argv}")

    def graphql(self, query, variables):
        if self.fail_mutation and self.fail_mutation in query:
            raise bootstrap.CommandError(
                "Your token has not been granted the required scopes to execute this query.")
        if "createProjectV2Field" in query:
            data = variables["input"]
            field = {"id": f"F_{data['name']}", "databaseId": self.database_id(),
                     "name": data["name"], "dataType": data["dataType"]}
            if data["dataType"] == "SINGLE_SELECT":
                field["options"] = [self.option(o["name"], o["color"], o["description"])
                                    for o in data["singleSelectOptions"]]
            self.board["fields"].append(field)
            return "{}"
        if "updateProjectV2Field" in query:
            data = variables["input"]
            names = [o["name"].casefold() for o in data["singleSelectOptions"]]
            if len(names) != len(set(names)):
                raise bootstrap.CommandError("Validation failed: option names must be unique")
            field = next(f for f in self.board["fields"] if f["id"] == data["fieldId"])
            field["options"] = [
                {"id": o.get("id") or self.option(o["name"])["id"], "name": o["name"],
                 "color": o["color"], "description": o["description"]}
                for o in data["singleSelectOptions"]
            ]
            return "{}"
        if "deleteProjectV2View" in query:
            view_id = variables["input"]["viewId"]
            if not any(v["id"] == view_id for v in self.board["views"]):
                raise bootstrap.CommandError("Could not resolve to a ProjectV2View")
            self.board["views"] = [v for v in self.board["views"] if v["id"] != view_id]
            self.deleted_views.append(view_id)
            self.view_events.append(("delete", view_id.removeprefix("V_")))
            return "{}"
        if "linkProjectV2ToRepository" in query:
            self.board["repositories"].append({"nameWithOwner": REPO})
            return "{}"
        if "workflows(" in query:
            self.workflow_requests.append((query, variables))
            if self.workflow_error:
                raise bootstrap.CommandError(self.workflow_error)
            if self.workflow_raw is not None:
                return self.workflow_raw
            # the query's `... on ProjectV2Owner` fragment matches only users and organizations
            if (variables["login"] != "acme" or self.board is None
                    or self.owner_type not in ("User", "Organization")):
                return json.dumps({"data": {"repositoryOwner": {}}})
            return json.dumps({"data": {"repositoryOwner": {"projectV2": {
                "workflows": {"nodes": self.workflows}}}}})
        if "repository(owner" in query:
            return json.dumps({"data": {"repository": {"id": "R_1"}}})
        if variables["login"] != "acme":
            return json.dumps({"data": {"repositoryOwner": None}})
        if self.board is None:
            raise bootstrap.CommandError("Could not resolve to a ProjectV2 with the number 3.")
        self.board_reads += 1
        views = {} if self.views_missing else {"views": {"nodes": self.board["views"]}}
        project = {
            "id": self.board["id"], "url": self.board["url"],
            "repositories": {"nodes": self.board["repositories"]},
            "fields": {"nodes": self.board["fields"]},
            **views,
        }
        return json.dumps({"data": {"repositoryOwner": {
            "__typename": self.owner_type, "projectV2": project}}})

    READ_ONLY = {"node_id": "RRS_x", "_links": {}, "source_type": "Repository", "source": REPO,
                 "current_user_can_bypass": "never", "created_at": "t0", "updated_at": "t1"}
    PRIVATE_ERROR = "gh: Fork PR approval is not allowed for private repositories. (Validation Failed)"
    WRITABLE = {"name", "target", "enforcement", "conditions", "rules", "bypass_actors"}

    def create_view(self, path, body):
        """POST users|orgs/<owner>/projectsV2/<number>/views: the path must match the owner type."""
        kind = "users" if self.owner_type == "User" else "orgs"
        if path != f"{kind}/acme/projectsV2/3/views":
            raise bootstrap.CommandError(f"gh: Not Found (HTTP 404): {path}")
        if self.view_create_error and self.view_create_only in (None, body["name"]):
            raise bootstrap.CommandError(self.view_create_error)
        self.view_requests.append((path, body))
        self.view_events.append(("create", body["name"]))
        known = {f["databaseId"] for f in self.board["fields"]}
        listed = [*body.get("visible_fields", []), *body.get("group_by", []),
                  *body.get("vertical_group_by", []), *(s[0] for s in body.get("sort_by", []))]
        if any(field_id not in known for field_id in listed):
            raise bootstrap.CommandError("gh: Validation Failed: unknown field (HTTP 422)")
        self.board["views"].append(self.view(
            body["name"], f"{body['layout'].upper()}_LAYOUT", body.get("filter"),
            sorts=len(body.get("sort_by", [])), groups=len(body.get("group_by", [])),
            vertical=len(body.get("vertical_group_by", []))))
        return json.dumps({"id": 7, "name": body["name"]})

    def rest(self, argv, body):
        path = next(arg for arg in argv[2:] if arg.startswith(("repos/", "users/", "orgs/")))
        route = path.split("?")[0]
        method = argv[argv.index("-X") + 1] if "-X" in argv else "GET"
        if route.endswith("/views"):
            assert method == "POST", argv
            return self.create_view(route, body)
        if route.endswith("/actions/organization-secrets"):
            return self.org_listing("secrets", self.org_secrets)
        if route.endswith("/actions/organization-variables"):
            return self.org_listing("variables", self.org_variables)
        if route.startswith("users/") and "--jq" in argv:  # the owner kind: `gh api users/<owner>`
            if self.owner_type_error:
                raise bootstrap.CommandError("gh: Not Found (HTTP 404)")
            return f"{self.owner_type}\n"
        if route == f"repos/{REPO}":
            return "true" if self.private else "false"
        if route.endswith("/actions/permissions/fork-pr-contributor-approval"):
            if self.private:
                raise bootstrap.CommandError(self.PRIVATE_ERROR)
            if self.fork_approval_error and (method != "GET" or self.fork_approval_error[1]):
                raise bootstrap.CommandError(self.fork_approval_error[0])
            if method == "GET":
                return json.dumps({"approval_policy": self.fork_approval})
            self.fork_approval = body["approval_policy"]
            return ""
        if method != "GET" and self.forbid_ruleset_writes:
            raise bootstrap.CommandError("gh: Resource not accessible by personal access token (HTTP 403)")
        if method == "GET" and route.endswith("/rulesets"):
            listed = list(self.rulesets)
            if "includes_parents=false" not in path:
                listed += self.org_rulesets
            return json.dumps([{"id": r["id"], "name": r["name"],
                                "source_type": r.get("source_type", "Repository")} for r in listed])
        if method == "GET":
            found = next(r for r in self.rulesets + self.org_rulesets if route.endswith(f"/{r['id']}"))
            return json.dumps({**self.READ_ONLY, **found})
        unknown = set(body) - self.WRITABLE
        if unknown:
            raise bootstrap.CommandError(f"Invalid request: unknown properties {sorted(unknown)} (HTTP 422)")
        if method == "POST":
            self.rulesets.append({"id": 11, **body})
        else:
            index = next(i for i, r in enumerate(self.rulesets) if route.endswith(f"/{r['id']}"))
            self.rulesets[index] = {"id": self.rulesets[index]["id"], **body}
        return "{}"

    def org_listing(self, key, names):
        if self.org_error:
            raise bootstrap.CommandError("gh: Not Found (HTTP 404)")
        return json.dumps({"total_count": len(names), key: [{"name": n} for n in names]})


class GitHubTestCase(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.write_context(1)

    def write_context(self, approvals):
        (self.root / "project-context.toml").write_text(CONTEXT.format(approvals=approvals))

    def github(self, run, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = bootstrap.main(["github", *args], root=self.root, run=run, is_tty=False)
        return code, out.getvalue(), err.getvalue()

    def managed(self, run):
        return next(r for r in run.rulesets if r["name"] == "Default branch protection")

    def rule(self, run, kind):
        return next(r for r in self.managed(run)["rules"] if r["type"] == kind)


class IsWriteTest(unittest.TestCase):
    """FakeGitHub.is_write must see every REST write spelling, or `writes` under-reports."""

    def test_rest_writes_are_writes(self):
        for argv in (
            ["gh", "api", "repos/o/r/rulesets", "--input", "f.json"],
            ["gh", "api", "repos/o/r/rulesets", "-X", "POST"],
            ["gh", "api", "repos/o/r/rulesets", "-XPOST"],
            ["gh", "api", "repos/o/r/rulesets", "--method", "PUT"],
            ["gh", "api", "repos/o/r/rulesets", "--method=DELETE"],
            ["gh", "api", "repos/o/r/rulesets", "--input=f.json"],
            ["gh", "api", "repos/o/r/rulesets", "-f", "a=b"],
            ["gh", "api", "repos/o/r/rulesets", "-F", "a=b"],
            ["gh", "api", "repos/o/r/rulesets", "-fa=b"],
            ["gh", "api", "repos/o/r/rulesets", "-Fa=b"],
            ["gh", "api", "repos/o/r/rulesets", "--field", "a=b"],
            ["gh", "api", "repos/o/r/rulesets", "--field=a=b"],
            ["gh", "api", "repos/o/r/rulesets", "--raw-field", "a=b"],
            ["gh", "api", "repos/o/r/rulesets", "--raw-field=a=b"],
        ):
            with self.subTest(argv=argv):
                self.assertTrue(FakeGitHub.is_write(argv, None))

    def test_an_explicit_get_keeps_fields_as_query_parameters(self):
        for argv in (
            ["gh", "api", "repos/o/r/rulesets", "-X", "GET", "-f", "a=b"],
            ["gh", "api", "repos/o/r/rulesets", "--method=GET", "--field=a=b"],
        ):
            with self.subTest(argv=argv):
                self.assertFalse(FakeGitHub.is_write(argv, None))

    def test_rest_methods_reads_every_spelling(self):
        for argv, methods in (
            (["gh", "api", "x"], []),
            (["gh", "api", "x", "-X", "POST"], ["POST"]),
            (["gh", "api", "x", "-XPUT"], ["PUT"]),
            (["gh", "api", "x", "--method", "delete"], ["delete"]),
            (["gh", "api", "x", "--method=PATCH"], ["PATCH"]),
            (["gh", "api", "x", "-X"], [""]),
            (["gh", "api", "x", "-X", "GET", "--method=POST"], ["GET", "POST"]),
        ):
            with self.subTest(argv=argv):
                self.assertEqual(methods, rest_methods(argv))

    def test_reads_are_not_writes(self):
        for argv in (
            ["gh", "api", "repos/o/r/rulesets"],
            ["gh", "api", "repos/o/r/rulesets", "-X", "GET"],
            ["gh", "api", "repos/o/r/rulesets", "-XGET"],
            ["gh", "api", "repos/o/r/rulesets", "--method=GET"],
        ):
            with self.subTest(argv=argv):
                self.assertFalse(FakeGitHub.is_write(argv, None))

    def test_graphql_query_is_a_read_and_mutation_a_write(self):
        argv = ["gh", "api", "graphql", "--input", "f.json"]
        self.assertFalse(FakeGitHub.is_write(argv, {"query": "query { viewer { id } }"}))
        self.assertTrue(FakeGitHub.is_write(argv, {"query": "mutation { x }"}))


class ModesTest(GitHubTestCase):
    def test_preview_lists_every_change_by_area_and_writes_nothing(self):
        run = FakeGitHub()
        code, out, _ = self.github(run)
        self.assertEqual(code, 0)
        self.assertEqual(run.writes, [])
        for line in (
            "Labels: create Epic",
            "Labels: create combined-spec-pr-approved",
            "Board: rename Status option Todo → Backlog",
            "Board: rename Status option In Progress → In progress",
            "Board: add Status option Planned",
            "Board: add Status option In review",
            "Board: create field Roadmap order",
            "Board: link to acme/widgets",
            "Ruleset: create Default branch protection (required approvals 1)",
        ):
            self.assertIn(line, out)
        self.assertLess(out.index("\nLabels:"), out.index("\nBoard: "))
        self.assertLess(out.index("\nBoard: "), out.index("\nRuleset:"))
        self.assertIn("--apply", out)

    def test_check_exits_1_on_drift_and_changes_nothing(self):
        run = FakeGitHub()
        code, out, _ = self.github(run, "--check")
        self.assertEqual(code, 1)
        self.assertEqual(run.writes, [])
        self.assertIn("Labels: create Epic", out)

    def test_apply_then_check_is_clean_and_a_second_apply_plans_nothing(self):
        run = FakeGitHub()
        code, _, _ = self.github(run, "--apply")
        self.assertEqual(code, 0)
        writes = len(run.writes)
        self.assertGreater(writes, 0)
        code, out, _ = self.github(run, "--check")
        self.assertEqual(code, 0)
        code, out, _ = self.github(run, "--apply")
        self.assertEqual(code, 0)
        self.assertEqual(len(run.writes), writes)
        self.assertIn("Nothing to change", out)
        self.assertNotIn("create", out)

    def test_apply_makes_exactly_the_needed_calls(self):
        run = FakeGitHub()
        self.github(run, "--apply")
        kinds = [call[:3] for call in run.writes if call[:2] == ["gh", "label"]]
        self.assertEqual(len(kinds), 7)
        self.assertEqual(sum(call[:3] == ["gh", "api", "graphql"] for call in run.writes), 3)
        posts = [call for call in run.writes if "-X" in call]
        self.assertEqual(len(posts), 1)
        self.assertEqual(posts[0][posts[0].index("-X") + 1], "POST")

    def test_header_names_repository_and_board_and_repo_view_runs_in_the_root(self):
        run = FakeGitHub()
        _, out, _ = self.github(run)
        self.assertEqual(
            out.splitlines()[0],
            "Repository: acme/widgets · Board: https://github.com/orgs/acme/projects/3",
        )
        self.assertEqual(run.cwds[("gh", "repo", "view")], self.root)

    def test_partial_apply_names_the_applied_and_failed_areas(self):
        run = FakeGitHub()
        run.fail_mutation = "updateProjectV2Field"
        code, _, err = self.github(run, "--apply")
        self.assertEqual(code, 2)
        self.assertIn("Applied completely: Labels", err)
        self.assertIn("failed: Board", err)
        self.assertEqual(len(run.labels), 7)
        self.assertEqual(run.rulesets, [])

    def test_missing_context_file_points_to_init(self):
        (self.root / "project-context.toml").unlink()
        code, _, err = self.github(FakeGitHub())
        self.assertEqual(code, 2)
        self.assertIn("bootstrap.py init", err)

    def test_apply_and_check_are_mutually_exclusive(self):
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
            self.github(FakeGitHub(), "--apply", "--check")


class NoBoardCheckTest(GitHubTestCase):
    def synced(self):
        run = FakeGitHub()
        self.github(run, "--apply")
        run.calls.clear()
        run.writes.clear()
        return run

    def test_clean_check_skips_the_board_and_the_credential_report(self):
        run = self.synced()
        code, out, _ = self.github(run, "--check", "--no-board")
        self.assertEqual(code, 0)
        self.assertEqual(out.splitlines()[0],
                         "Repository: acme/widgets · Board: not checked (--no-board)")
        self.assertIn("Nothing to change: labels, ruleset and fork PR approval match.", out)
        for text in ("Manual step", "Board workflow", "credential", "secret", "variable"):
            self.assertNotIn(text, out)
        self.assertFalse([c for c in run.calls if c[:3] == ["gh", "api", "graphql"]])
        self.assertFalse([c for c in run.calls if c[:3] == ["gh", "secret", "list"]
                          or c[:3] == ["gh", "variable", "list"]
                          or any("organization-secrets" in a or "organization-variables" in a
                                 or "/actions/secrets" in a or "/actions/variables" in a
                                 for a in c)])
        self.assertEqual(run.writes, [])

    def test_drift_exits_1_without_board_lines(self):
        run = self.synced()
        run.labels.clear()
        code, out, _ = self.github(run, "--check", "--no-board")
        self.assertEqual(code, 1)
        self.assertIn("Labels: create Epic", out)
        self.assertNotIn("Nothing to change", out)
        self.assertFalse([c for c in run.calls if c[:3] == ["gh", "api", "graphql"]])

    def test_the_owner_is_still_validated(self):
        run = self.synced()
        self.write_context(1)
        text = (self.root / "project-context.toml").read_text().replace("acme", "other")
        (self.root / "project-context.toml").write_text(text)
        code, _, err = self.github(run, "--check", "--no-board")
        self.assertEqual(code, 2)
        self.assertIn("github_project.owner", err)

    def test_no_board_without_check_is_a_usage_error(self):
        for args in (("--no-board",), ("--apply", "--no-board")):
            with self.subTest(args=args):
                err = io.StringIO()
                with self.assertRaises(SystemExit) as raised, contextlib.redirect_stderr(err):
                    bootstrap.main(["github", *args], root=self.root, run=FakeGitHub(),
                                   is_tty=False)
                self.assertEqual(raised.exception.code, 2)
                self.assertIn("--no-board", err.getvalue())

    def test_a_caller_namespace_without_the_flag_still_works(self):
        run = FakeGitHub()
        args = bootstrap.argparse.Namespace(check=False, apply=False, allow_weaken=False)
        out = []
        bootstrap_github.run_github(args, self.root, run, lambda: "acme/widgets", out=out.append)
        self.assertIn("Board: https://github.com/orgs/acme/projects/3", out[0])


class PlanSettingsTest(GitHubTestCase):
    def context(self):
        return bootstrap_github.project_context.load_context(self.root / "project-context.toml")

    def test_it_composes_every_area_and_returns_the_board_url(self):
        plan, url = bootstrap_github.plan_settings(REPO, self.context(), FakeGitHub())

        self.assertEqual("https://github.com/orgs/acme/projects/3", url)
        self.assertEqual({"Labels", "Board", "Ruleset"}, {area for area, _ in plan.lines})

    def test_a_board_owner_other_than_the_repository_owner_is_refused_before_any_call(self):
        run = FakeGitHub()

        with self.assertRaisesRegex(ValueError, "github_project.owner must match"):
            bootstrap_github.plan_settings("other/widgets", self.context(), run)

        self.assertEqual([], run.calls)

    def test_it_only_reads(self):
        run = FakeGitHub()

        bootstrap_github.plan_settings(REPO, self.context(), run)

        self.assertEqual([], run.writes)


class LabelsTest(GitHubTestCase):
    def test_only_differing_labels_are_updated(self):
        run = FakeGitHub()
        for name, color, description in bootstrap_github.LABELS:
            run.labels[name] = (color.lower(), description)  # color case does not matter
        run.labels["Epic"] = ("000000", "Epic")
        del run.labels["abandoned"]
        _, out, _ = self.github(run)
        self.assertIn("Labels: update Epic", out)
        self.assertIn("Labels: create abandoned", out)
        self.assertEqual(out.count("Labels:"), 2)

    def test_override_labels_are_marked_human_only(self):
        by_name = {name: description for name, _, description in bootstrap_github.LABELS}
        for name in ("combined-spec-pr-approved", "prerequisites-acknowledged"):
            self.assertIn("human", by_name[name].lower())


class LabelCaseTest(GitHubTestCase):
    def test_case_variants_are_renamed_not_recreated(self):
        run = FakeGitHub()
        run.labels["epic"] = ("6A0DAD", "Roadmap entry - parent for Phase issues")
        _, out, _ = self.github(run, "--apply")
        self.assertIn("Labels: rename epic → Epic", out)
        self.assertIn("Epic", run.labels)
        self.assertNotIn("epic", run.labels)
        code, _, _ = self.github(run, "--check")
        self.assertEqual(code, 0)


class BoardTest(GitHubTestCase):
    def test_fresh_board_options_are_renamed_not_duplicated(self):
        run = FakeGitHub()
        ids = {o["name"]: o["id"] for o in run.board["fields"][1]["options"]}
        self.github(run, "--apply")
        after = run.board["fields"][1]["options"]
        self.assertEqual([o["name"] for o in after],
                         ["Backlog", "Planned", "In progress", "In review", "Done"])
        self.assertEqual(
            [o["id"] for o in after if o["name"] != "Planned" and o["name"] != "In review"],
            [ids["Todo"], ids["In Progress"], ids["Done"]],
        )
        self.assertTrue(all(o["color"] for o in after))

    def test_existing_backlog_leaves_todo_as_an_unmanaged_note_not_drift(self):
        run = FakeGitHub(status_options=["Todo", "Backlog", "Planned"])
        ids = {o["name"]: o["id"] for o in run.board["fields"][1]["options"]}
        _, out, _ = self.github(run, "--apply")
        after = run.board["fields"][1]["options"]
        self.assertEqual([o["name"] for o in after],
                         ["Backlog", "Planned", "In progress", "In review", "Done", "Todo"])
        self.assertEqual(after[0]["id"], ids["Backlog"])
        self.assertEqual(after[-1]["id"], ids["Todo"])
        self.assertIn("Todo", out.split("Note")[1])
        code, out, _ = self.github(run, "--check")
        self.assertEqual(code, 0)
        self.assertIn("Todo", out)

    def test_names_match_case_insensitively_and_no_change_means_no_reorder(self):
        run = FakeGitHub(status_options=["done", "Planned", "Backlog", "In progress", "In review"])
        _, out, _ = self.github(run)
        self.assertIn("Board: rename Status option done → Done", out)
        run = FakeGitHub(status_options=["Planned", "Backlog", "In progress", "In review", "Done"])
        run.board["repositories"].append({"nameWithOwner": REPO})
        run.board["fields"].append({"id": "F_O", "name": "Roadmap order", "dataType": "NUMBER"})
        code, _, _ = self.github(run, "--check")
        self.assertEqual(code, 1)  # only the ruleset and labels differ, not the board
        _, out, _ = self.github(run)
        self.assertEqual([l for l in out.splitlines() if l.startswith("Board: ")], [])

    def test_duplicate_case_variants_stop_with_a_clear_error(self):
        run = FakeGitHub(status_options=["In Progress", "In progress", "Done"])
        code, _, err = self.github(run)
        self.assertEqual(code, 2)
        self.assertIn("In Progress", err)
        self.assertIn("delete or rename", err)

    def test_exact_name_is_preferred_over_a_case_variant(self):
        run = FakeGitHub(status_options=["Todo", "In progress", "Done"])
        ids = {o["name"]: o["id"] for o in run.board["fields"][1]["options"]}
        self.github(run, "--apply")
        kept = {o["name"]: o["id"] for o in run.board["fields"][1]["options"]}
        self.assertEqual(kept["In progress"], ids["In progress"])

    def test_roadmap_order_of_another_type_is_an_error(self):
        run = FakeGitHub()
        run.board["fields"].append({"id": "F_O", "name": "Roadmap order", "dataType": "TEXT"})
        code, _, err = self.github(run)
        self.assertEqual(code, 2)
        self.assertIn("NUMBER", err)
        self.assertIn("Roadmap order", err)

    def test_board_scope_error_gets_the_auth_refresh_hint(self):
        run = FakeGitHub()
        run.fail_mutation = "updateProjectV2Field"
        code, _, err = self.github(run, "--apply")
        self.assertEqual(code, 2)
        self.assertIn("gh auth refresh -s project", err)

    def test_complete_board_plans_nothing(self):
        run = FakeGitHub(status_options=["Backlog", "Planned", "In progress", "In review", "Done"])
        run.board["repositories"].append({"nameWithOwner": "Acme/Widgets"})
        run.board["fields"].append({"id": "F_ORDER", "name": "Roadmap order", "dataType": "NUMBER"})
        _, out, _ = self.github(run)
        self.assertEqual([l for l in out.splitlines() if l.startswith("Board: ")], [])

    def test_missing_board_suggests_create_board(self):
        code, _, err = self.github(FakeGitHub(board=False))
        self.assertEqual(code, 2)
        self.assertIn("gh project create --owner acme --title widgets", err)
        self.assertIn("github_project.number", err)
        self.assertNotIn("--create-board", err)

    def test_user_and_organization_owned_boards_both_work(self):
        for owner_type in ("User", "Organization"):
            run = FakeGitHub(owner_type=owner_type)
            code, out, _ = self.github(run)
            self.assertEqual(code, 0, owner_type)
            self.assertIn("Board: add Status option Planned", out)

    MANUAL = (
        "Manual step (the API cannot read or set it): in "
        "https://github.com/orgs/acme/projects/3 open Workflows and check that "
        '"Pull request linked to issue" is enabled with Status = In review; '
        "set it if not.")

    def test_manual_workflow_step_is_printed_with_the_board_url_after_apply(self):
        code, out, _ = self.github(FakeGitHub(), "--apply")
        self.assertEqual(code, 0)
        self.assertIn(self.MANUAL, out)
        self.assertGreater(out.index(self.MANUAL), out.index("Applied "))

    def test_a_preview_with_changes_has_no_manual_step(self):
        code, out, _ = self.github(FakeGitHub())
        self.assertEqual(code, 0)
        self.assertIn("Labels: create", out)
        self.assertNotIn("Manual step", out)

    def test_a_preview_with_nothing_to_change_has_the_manual_step(self):
        run = FakeGitHub()
        self.github(run, "--apply")
        code, out, _ = self.github(run)
        self.assertEqual(code, 0)
        self.assertIn("Nothing to change", out)
        self.assertIn(self.MANUAL, out)

    def test_check_with_drift_still_exits_one_and_has_the_manual_step(self):
        code, out, _ = self.github(FakeGitHub(), "--check")
        self.assertEqual(code, 1)
        self.assertIn(self.MANUAL, out)

    def test_manual_step_is_not_drift(self):
        run = FakeGitHub()
        self.github(run, "--apply")
        code, out, _ = self.github(run, "--check")
        self.assertEqual(code, 0)
        self.assertIn("Manual step", out)

    def assert_one_blank_line_before_manual(self, out):
        lines = out.splitlines()
        index = lines.index(self.MANUAL)
        self.assertEqual("", lines[index - 1], out)
        self.assertNotEqual("", lines[index - 2], out)

    def test_apply_with_nothing_to_change_prints_the_manual_step_and_exits_zero(self):
        run = FakeGitHub()
        self.github(run, "--apply")
        code, out, _ = self.github(run, "--apply")
        self.assertEqual(code, 0)
        self.assertIn("Nothing to change", out)
        self.assertEqual(1, out.count(self.MANUAL))
        self.assert_one_blank_line_before_manual(out)

    def test_one_blank_line_precedes_the_manual_step_wherever_it_is_printed(self):
        run = FakeGitHub()
        _, out, _ = self.github(run, "--apply")
        self.assert_one_blank_line_before_manual(out)
        _, out, _ = self.github(run)
        self.assert_one_blank_line_before_manual(out)
        _, out, _ = self.github(run, "--check")
        self.assert_one_blank_line_before_manual(out)
        _, out, _ = self.github(FakeGitHub(), "--check")
        self.assert_one_blank_line_before_manual(out)


class AutoAddLineTest(GitHubTestCase):
    """Contract: contracts/github-output.md (the four lines and "Placement, per mode")."""

    URL = "https://github.com/orgs/acme/projects/3"
    PREFIX = 'Board workflow "Auto-add to project":'
    MANUAL = BoardTest.MANUAL
    ON = PREFIX + " on (its repository and filter are not checked)"
    ERROR = PREFIX + " could not be read"
    OFF = (PREFIX + f' off. To do: in {URL} open Workflows, edit the existing '
           '"Auto-add to project" workflow (do not create another), choose this repository and '
           'set the filter "is:issue is:open" (not "label:bug", not pull requests); existing '
           "issues are added only when they are next updated.")
    NOT_LISTED = (PREFIX + f" not found in the board's list. To do: in {URL} open Workflows, "
                  'check it, and edit or enable the existing "Auto-add to project" workflow '
                  '(do not create another) with this repository and the filter "is:issue is:open" '
                  '(not "label:bug", not pull requests); existing issues are added only when they '
                  "are next updated.")

    def applied(self):
        run = FakeGitHub()
        self.github(run, "--apply")
        return run

    @staticmethod
    def state(run, state):
        run.workflows = [w for w in run.workflows if w["name"] != "Auto-add to project"]
        if state == "off":
            run.workflows.append({"name": "Auto-add to project", "enabled": False})
        elif state == "on":
            run.workflows.append({"name": "Auto-add to project", "enabled": True})
        elif state == "error":
            run.workflow_error = "boom"

    LINES = {"on": ON, "error": ERROR, "off": OFF, "not_listed": NOT_LISTED}

    def lines_of(self, out):
        return [line for line in out.splitlines() if line.startswith(self.PREFIX)]

    def test_the_four_lines_are_printed_exactly_in_every_state(self):
        for state, expected in self.LINES.items():
            run = self.applied()
            self.state(run, state)
            _, out, _ = self.github(run, "--check")
            self.assertEqual([expected], self.lines_of(out), state)

    def test_a_failed_read_prints_could_not_be_read_and_never_raises_or_exits_2(self):
        run = self.applied()
        self.state(run, "error")
        code, out, err = self.github(run, "--check")
        self.assertEqual(0, code, err)
        self.assertEqual("", err)
        self.assertIn(self.ERROR, out)
        code, out, err = self.github(run, "--apply")
        self.assertEqual(0, code, err)
        self.assertIn(self.ERROR, out)

    def test_a_malformed_read_prints_could_not_be_read(self):
        run = self.applied()
        run.workflow_raw = "not json"
        code, out, _ = self.github(run, "--check")
        self.assertEqual(0, code)
        self.assertIn(self.ERROR, out)

    def test_check_exit_codes_are_unchanged_by_the_workflow_state(self):
        for state in self.LINES:
            run = self.applied()
            self.state(run, state)
            code, _, _ = self.github(run, "--check")
            self.assertEqual(0, code, f"{state}: auto-add is not drift")
            code, _, _ = self.github(self.state_run(state), "--check")
            self.assertEqual(1, code, f"{state}: drift still exits 1")

    def state_run(self, state):
        run = FakeGitHub()
        self.state(run, state)
        return run

    def assert_order(self, out, *markers):
        positions = [out.index(marker) for marker in markers]
        self.assertEqual(sorted(positions), positions, out)
        self.assertEqual(1, out.count(self.PREFIX), out)

    def credential_line(self, out):
        return next(line for line in out.splitlines() if line.startswith("Board credential:"))

    def test_check_places_the_line_after_the_manual_line_and_before_the_credentials(self):
        for state, expected in self.LINES.items():
            run = self.applied()
            self.state(run, state)
            _, out, _ = self.github(run, "--check")
            self.assert_order(out, self.MANUAL, expected, self.credential_line(out))
            self.assertIn("\n\n" + self.MANUAL + "\n" + expected + "\n", out)

    def test_a_preview_with_no_changes_has_the_same_placement(self):
        for state, expected in self.LINES.items():
            run = self.applied()
            self.state(run, state)
            _, out, _ = self.github(run)
            self.assertIn("Nothing to change", out)
            self.assert_order(out, self.MANUAL, expected, self.credential_line(out))

    def test_a_preview_with_changes_has_the_line_after_a_blank_and_before_the_hint(self):
        for state, expected in self.LINES.items():
            run = self.state_run(state)
            _, out, _ = self.github(run)
            self.assertNotIn("Manual step", out)
            self.assert_order(out, "Labels: create", "\n\n" + expected + "\n",
                              self.credential_line(out), "Preview only")

    def test_apply_has_the_line_before_applied_and_the_manual_line_last(self):
        for state, expected in self.LINES.items():
            run = self.state_run(state)
            _, out, _ = self.github(run, "--apply")
            self.assert_order(out, "\n\n" + expected + "\n", self.credential_line(out),
                              "Applied ", "\n\n" + self.MANUAL)
            self.assertEqual(self.MANUAL, out.rstrip("\n").splitlines()[-1])

    def test_apply_with_nothing_to_change_has_the_line_once_before_the_manual_line(self):
        run = self.applied()
        _, out, _ = self.github(run, "--apply")
        self.assertIn("Nothing to change", out)
        self.assert_order(out, "\n\n" + self.ON + "\n", self.credential_line(out),
                          "\n\n" + self.MANUAL)

    def test_the_pull_request_linked_manual_line_is_unconditional(self):
        for state in self.LINES:
            run = self.applied()
            self.state(run, state)
            _, out, _ = self.github(run, "--check")
            self.assertEqual(1, out.count(self.MANUAL), state)

    def test_the_board_workflows_are_read_with_exactly_one_extra_graphql_call(self):
        run = self.applied()
        before = len(run.workflow_requests)
        self.github(run, "--check")
        self.assertEqual(1, len(run.workflow_requests) - before)
        run = FakeGitHub()
        self.github(run, "--apply")
        self.assertEqual(1, len(run.workflow_requests))

    def test_the_line_is_escaped_like_the_others_and_holds_the_board_url(self):
        run = self.applied()
        self.state(run, "off")
        run.board["url"] = f"{self.URL}{BIDI}"
        _, out, _ = self.github(run, "--check")
        self.assertFalse(raw_unsafe(out), repr(out))
        line = self.lines_of(out)[0]
        self.assertIn("in https://github.com/orgs/acme/projects/3\\u202e open Workflows", line)


class RulesetTest(GitHubTestCase):
    def test_new_ruleset_has_the_managed_rules(self):
        run = FakeGitHub()
        self.github(run, "--apply")
        ruleset = self.managed(run)
        self.assertEqual(ruleset["enforcement"], "active")
        self.assertEqual(ruleset["target"], "branch")
        self.assertEqual(ruleset["conditions"]["ref_name"]["include"], ["~DEFAULT_BRANCH"])
        self.assertEqual({r["type"] for r in ruleset["rules"]},
                         {"deletion", "non_fast_forward", "pull_request", "required_status_checks"})
        pull_request = self.rule(run, "pull_request")["parameters"]
        self.assertEqual(pull_request["required_approving_review_count"], 1)
        self.assertTrue(pull_request["require_last_push_approval"])
        self.assertFalse(pull_request["require_extra_approval_for_unattributed_changes"])
        self.assertEqual(pull_request["allowed_merge_methods"], ["merge", "squash", "rebase"])
        checks = self.rule(run, "required_status_checks")["parameters"]
        self.assertTrue(checks["strict_required_status_checks_policy"])
        self.assertEqual(
            [(c["context"], c["integration_id"]) for c in checks["required_status_checks"]],
            [(name, 15368) for name in bootstrap_github.REQUIRED_CHECKS],
        )

    def test_creating_a_ruleset_with_zero_approvals_prints_a_notice(self):
        notice = "Note: the new ruleset requires no independent approval for the main branch"
        self.write_context(0)
        _, out, _ = self.github(FakeGitHub(), "--apply")
        self.assertIn(notice, out)
        self.write_context(1)
        _, out, _ = self.github(FakeGitHub(), "--apply")
        self.assertNotIn(notice, out)

    def test_approval_counts_zero_one_and_two(self):
        for approvals, last_push in ((0, False), (1, True), (2, True)):
            self.write_context(approvals)
            run = FakeGitHub()
            self.github(run, "--apply")
            parameters = self.rule(run, "pull_request")["parameters"]
            self.assertEqual(parameters["required_approving_review_count"], approvals)
            self.assertEqual(parameters["require_last_push_approval"], last_push)

    def existing(self, run, approvals=1):
        self.write_context(approvals)
        self.github(run, "--apply")
        ruleset = self.managed(run)
        ruleset["rules"].insert(2, {"type": "copilot_code_review",
                                    "parameters": {"review_on_push": True}})
        pull_request = self.rule(run, "pull_request")["parameters"]
        pull_request["dismiss_stale_reviews_on_push"] = True
        pull_request["require_extra_approval_for_unattributed_changes"] = True
        ruleset["bypass_actors"] = [{"actor_id": 5, "actor_type": "RepositoryRole",
                                     "bypass_mode": "always"}]
        run.calls.clear()
        run.writes.clear()

    def test_existing_ruleset_changes_only_managed_values(self):
        run = FakeGitHub()
        self.existing(run)
        self.write_context(2)
        _, out, _ = self.github(run, "--apply")
        self.assertIn("Ruleset: required approvals 1 → 2", out)
        rules = self.managed(run)["rules"]
        self.assertIn("copilot_code_review", [r["type"] for r in rules])
        parameters = self.rule(run, "pull_request")["parameters"]
        self.assertEqual(parameters["required_approving_review_count"], 2)
        self.assertTrue(parameters["dismiss_stale_reviews_on_push"])
        self.assertTrue(parameters["require_extra_approval_for_unattributed_changes"])
        self.assertEqual(self.managed(run)["bypass_actors"][0]["actor_id"], 5)
        puts = [call for call in run.writes if "-X" in call]
        self.assertEqual([call[call.index("-X") + 1] for call in puts], ["PUT"])
        self.assertTrue(puts[0][puts[0].index("-X") + 2].endswith("/rulesets/11"))

    def test_lowering_to_zero_keeps_the_pull_request_rule(self):
        run = FakeGitHub()
        self.existing(run)
        self.write_context(0)
        _, out, _ = self.github(run, "--apply", "--allow-weaken")
        self.assertIn("required approvals 1 → 0", out)
        self.assertIn("last-push approval true → false", out)
        parameters = self.rule(run, "pull_request")["parameters"]
        self.assertEqual(parameters["required_approving_review_count"], 0)
        self.assertFalse(parameters["require_last_push_approval"])

    def test_two_approvals_turn_on_stale_review_dismissal(self):
        run = FakeGitHub()
        self.write_context(2)
        self.github(run, "--apply")
        parameters = self.rule(run, "pull_request")["parameters"]
        self.assertTrue(parameters["dismiss_stale_reviews_on_push"])

    def test_existing_ruleset_gets_stale_dismissal_when_two_are_required(self):
        run = FakeGitHub()
        self.existing(run)
        self.rule(run, "pull_request")["parameters"]["dismiss_stale_reviews_on_push"] = False
        self.write_context(2)
        _, out, _ = self.github(run, "--apply")
        self.assertIn("Ruleset: dismiss stale reviews on push false → true", out)
        self.assertTrue(self.rule(run, "pull_request")["parameters"]["dismiss_stale_reviews_on_push"])

    def test_up_to_one_approval_keeps_the_existing_stale_dismissal_value(self):
        for existing in (True, False):
            run = FakeGitHub()
            self.existing(run)
            self.rule(run, "pull_request")["parameters"]["dismiss_stale_reviews_on_push"] = existing
            self.write_context(1)
            code, out, _ = self.github(run, "--check")
            self.assertEqual(code, 0, out)
            self.assertNotIn("dismiss", out)

    def test_a_missing_stale_dismissal_key_is_not_drift_below_two_approvals(self):
        for approvals in (0, 1):
            run = FakeGitHub()
            self.existing(run, approvals=approvals)
            del self.rule(run, "pull_request")["parameters"]["dismiss_stale_reviews_on_push"]
            code, out, _ = self.github(run, "--check")
            self.assertEqual(code, 0, out)
            self.assertNotIn("dismiss", out)
            self.assertNotIn("false → false", out)

    def test_an_existing_ruleset_with_bypass_actors_prints_a_note(self):
        run = FakeGitHub()
        self.existing(run)
        code, out, _ = self.github(run, "--check")
        self.assertEqual(code, 0, out)
        self.assertIn("Note:", out)
        self.assertIn("bypass_actors", out)

    def test_a_ruleset_without_bypass_actors_prints_no_bypass_note(self):
        run = FakeGitHub()
        self.existing(run)
        self.managed(run)["bypass_actors"] = []
        _, out, _ = self.github(run, "--check")
        self.assertNotIn("bypass_actors", out)

    def test_new_ruleset_with_one_approval_does_not_dismiss(self):
        run = FakeGitHub()
        self.github(run, "--apply")
        parameters = self.rule(run, "pull_request")["parameters"]
        self.assertFalse(parameters["dismiss_stale_reviews_on_push"])

    def test_lowering_approvals_is_refused_without_allow_weaken(self):
        run = FakeGitHub()
        self.existing(run, approvals=2)
        self.write_context(1)
        code, out, _ = self.github(run, "--apply")
        self.assertEqual(code, 0)
        self.assertIn(
            "Warning: required approvals 2 → 1 (rerun with --allow-weaken to apply)", out)
        self.assertEqual([call for call in run.writes if "-X" in call], [])
        parameters = self.rule(run, "pull_request")["parameters"]
        self.assertEqual(parameters["required_approving_review_count"], 2)

    def test_a_preview_with_only_ruleset_warnings_keeps_the_manual_step(self):
        run = FakeGitHub()
        self.github(run, "--apply")
        self.existing(run, approvals=2)
        self.write_context(1)
        code, out, _ = self.github(run)
        self.assertEqual(code, 0)
        self.assertIn("Warning: required approvals 2 → 1", out)
        self.assertNotIn("Nothing to change", out)
        self.assertEqual(1, out.count(BoardTest.MANUAL))
        lines = out.splitlines()
        self.assertEqual("", lines[lines.index(BoardTest.MANUAL) - 1])

    def test_lowering_from_one_to_zero_is_refused_without_allow_weaken(self):
        run = FakeGitHub()
        self.existing(run, approvals=1)
        self.write_context(0)
        code, out, _ = self.github(run, "--apply")
        self.assertEqual(code, 0)
        self.assertIn("Warning: required approvals 1 → 0 (rerun with --allow-weaken to apply)", out)
        self.assertEqual([call for call in run.writes if "-X" in call], [])
        parameters = self.rule(run, "pull_request")["parameters"]
        self.assertEqual(parameters["required_approving_review_count"], 1)

    def test_refused_weakening_is_drift_under_check(self):
        run = FakeGitHub()
        self.existing(run, approvals=2)
        self.write_context(1)
        code, out, _ = self.github(run, "--check")
        self.assertEqual(code, 1)
        self.assertIn("--allow-weaken", out)
        self.assertNotIn("Nothing to change", out)

    def test_lowering_approvals_is_applied_with_allow_weaken(self):
        run = FakeGitHub()
        self.existing(run, approvals=2)
        self.write_context(1)
        self.github(run, "--apply", "--allow-weaken")
        parameters = self.rule(run, "pull_request")["parameters"]
        self.assertEqual(parameters["required_approving_review_count"], 1)

    def test_other_changes_still_apply_next_to_a_refused_weakening(self):
        run = FakeGitHub()
        self.existing(run, approvals=2)
        ruleset = self.managed(run)
        ruleset["rules"] = [r for r in ruleset["rules"] if r["type"] != "deletion"]
        self.write_context(1)
        self.github(run, "--apply")
        self.assertIn("deletion", [r["type"] for r in self.managed(run)["rules"]])
        parameters = self.rule(run, "pull_request")["parameters"]
        self.assertEqual(parameters["required_approving_review_count"], 2)

    def test_turning_off_last_push_approval_is_refused_without_allow_weaken(self):
        run = FakeGitHub()
        self.existing(run)
        self.write_context(0)
        self.rule(run, "pull_request")["parameters"]["required_approving_review_count"] = 0
        _, out, _ = self.github(run, "--apply")
        self.assertIn("Warning: last-push approval true → false", out)
        self.assertTrue(self.rule(run, "pull_request")["parameters"]["require_last_push_approval"])

    def test_missing_managed_pieces_are_added_to_an_existing_ruleset(self):
        run = FakeGitHub()
        self.existing(run)
        ruleset = self.managed(run)
        ruleset["enforcement"] = "disabled"
        ruleset["rules"] = [r for r in ruleset["rules"] if r["type"] != "deletion"]
        checks = self.rule(run, "required_status_checks")["parameters"]
        checks["required_status_checks"] = checks["required_status_checks"][:2] + [
            {"context": "Extra check"}]
        _, out, _ = self.github(run, "--apply")
        self.assertIn("Ruleset: enforcement disabled → active", out)
        self.assertIn("Ruleset: add rule deletion", out)
        self.assertIn("Ruleset: add required check Roadmap prerequisites", out)
        contexts = [c["context"] for c in
                    self.rule(run, "required_status_checks")["parameters"]["required_status_checks"]]
        self.assertIn("Extra check", contexts)
        self.assertEqual(len(contexts), len(bootstrap_github.REQUIRED_CHECKS) + 1)
        code, _, _ = self.github(run, "--check")
        self.assertEqual(code, 0)

    def test_the_yaml_and_json_format_check_is_required_and_added_to_an_existing_ruleset(self):
        self.assertIn("YAML and JSON format", bootstrap_github.REQUIRED_CHECKS)
        run = FakeGitHub()
        self.existing(run)
        checks = self.rule(run, "required_status_checks")["parameters"]
        checks["required_status_checks"] = [
            c for c in checks["required_status_checks"] if c["context"] != "YAML and JSON format"]
        _, out, _ = self.github(run, "--apply")
        self.assertIn("Ruleset: add required check YAML and JSON format", out)

    def test_the_secret_scan_check_is_required_and_added_to_an_existing_ruleset(self):
        self.assertIn("Secret scan", bootstrap_github.REQUIRED_CHECKS)
        run = FakeGitHub()
        self.existing(run)
        checks = self.rule(run, "required_status_checks")["parameters"]
        checks["required_status_checks"] = [
            c for c in checks["required_status_checks"] if c["context"] != "Secret scan"]
        _, out, _ = self.github(run, "--apply")
        self.assertIn("Ruleset: add required check Secret scan", out)
        code, _, _ = self.github(run, "--check")
        self.assertEqual(code, 0)

    def strict_setting(self, run):
        return self.rule(run, "required_status_checks")["parameters"]

    def test_a_new_ruleset_requires_up_to_date_branches(self):
        rule = next(r for r in bootstrap_github.new_ruleset(1)["rules"]
                    if r["type"] == "required_status_checks")
        self.assertTrue(rule["parameters"]["strict_required_status_checks_policy"])

    def test_a_false_or_missing_up_to_date_setting_is_planned_and_applied(self):
        for setting in (False, None):
            with self.subTest(setting=setting):
                run = FakeGitHub()
                self.existing(run)
                parameters = self.strict_setting(run)
                if setting is None:
                    del parameters["strict_required_status_checks_policy"]
                else:
                    parameters["strict_required_status_checks_policy"] = setting
                _, out, _ = self.github(run, "--apply")
                self.assertIn("Ruleset: require up-to-date branches", out)
                self.assertTrue(self.strict_setting(run)["strict_required_status_checks_policy"])
                code, _, _ = self.github(run, "--check")
                self.assertEqual(code, 0)

    def test_check_reports_a_missing_up_to_date_setting_as_drift(self):
        run = FakeGitHub()
        self.existing(run)
        self.strict_setting(run)["strict_required_status_checks_policy"] = False
        code, out, _ = self.github(run, "--check")
        self.assertEqual(code, 1)
        self.assertIn("require up-to-date branches", out)
        self.assertEqual([call for call in run.writes if "-X" in call], [])

    def test_allow_weaken_never_turns_the_up_to_date_setting_off(self):
        run = FakeGitHub()
        self.existing(run)
        self.write_context(0)
        self.github(run, "--apply", "--allow-weaken")
        self.assertTrue(self.strict_setting(run)["strict_required_status_checks_policy"])

    def test_organization_ruleset_with_the_same_name_is_never_matched(self):
        run = FakeGitHub()
        _, out, _ = self.github(run)
        self.assertIn("Ruleset: create", out)
        listing = next(c for c in run.calls if c[:2] == ["gh", "api"] and c[2].endswith(
            "includes_parents=false") or c[:2] == ["gh", "api"] and "includes_parents=false" in c[2])
        self.assertIn("/rulesets?", listing[2])
        self.github(run, "--apply")
        self.assertEqual(len(run.rulesets), 1)

    def test_404_on_read_says_repository_or_ruleset_not_found(self):
        run = FakeGitHub()
        original = run.rest

        def missing(argv, body):
            if "/rulesets" in argv[-1]:
                raise bootstrap.CommandError("gh: Not Found (HTTP 404)")
            return original(argv, body)

        run.rest = missing
        code, _, err = self.github(run)
        self.assertEqual(code, 2)
        self.assertIn("repository or ruleset not found", err)
        self.assertIn("gh repo view", err)
        self.assertNotIn("repository admin", err)

    def test_403_asks_for_an_admin(self):
        run = FakeGitHub()
        run.forbid_ruleset_writes = True
        code, _, err = self.github(run, "--apply")
        self.assertEqual(code, 2)
        self.assertIn("ask a repository admin to run `bootstrap.py github --apply`", err)
        self.assertIn("plan that supports rulesets", err)

    def test_404_is_treated_like_403(self):
        run = FakeGitHub()
        original = run.rest

        def deny(argv, body):
            if "-X" in argv:
                raise bootstrap.CommandError("gh: Not Found (HTTP 404)")
            return original(argv, body)

        run.rest = deny
        code, _, err = self.github(run, "--apply")
        self.assertEqual(code, 2)
        self.assertIn("repository admin", err)

    PLAN_ERROR = ("gh: Upgrade to GitHub Pro or make this repository public to enable this "
                  "feature. (HTTP 403)")

    def test_a_plan_without_rulesets_gets_a_plan_message_on_write(self):
        run = FakeGitHub()
        original = run.rest

        def plan(argv, body):
            if "-X" in argv:
                raise bootstrap.CommandError(self.PLAN_ERROR)
            return original(argv, body)

        run.rest = plan
        code, _, err = self.github(run, "--apply")
        self.assertEqual(code, 2)
        self.assertIn("public repository or a GitHub plan", err)
        self.assertNotIn("ask a repository admin", err)

    def test_a_plan_without_rulesets_gets_a_plan_message_on_read(self):
        run = FakeGitHub()

        def plan(argv, body):
            raise bootstrap.CommandError(self.PLAN_ERROR)

        run.rest = plan
        code, _, err = self.github(run)
        self.assertEqual(code, 2)
        self.assertIn("public repository or a GitHub plan", err)
        self.assertNotIn("ask a repository admin", err)


class ForkApprovalTest(GitHubTestCase):
    ROUTE = "actions/permissions/fork-pr-contributor-approval"

    def run_with(self, policy):
        run = FakeGitHub()
        run.fork_approval = policy
        return run

    def put(self, run):
        return [c for c in run.writes if any(self.ROUTE in a for a in c)]

    def test_first_time_policy_is_planned_and_not_written_in_preview(self):
        run = self.run_with("first_time_contributors")

        code, out, _ = self.github(run)

        self.assertEqual(0, code)
        self.assertIn(
            "Actions: fork PR approval first_time_contributors → all_external_contributors", out
        )
        self.assertEqual([], self.put(run))

    def test_apply_writes_the_policy_then_check_is_clean(self):
        run = self.run_with("first_time_contributors")

        self.github(run, "--apply")

        self.assertEqual("all_external_contributors", run.fork_approval)
        self.assertEqual(1, len(self.put(run)))
        self.assertIn("PUT", self.put(run)[0])
        code, _, _ = self.github(run, "--check")
        self.assertEqual(0, code)

    def test_check_reports_drift(self):
        run = self.run_with("first_time_contributors_new_to_github")

        code, _, _ = self.github(run, "--check")

        self.assertEqual(1, code)
        self.assertEqual([], self.put(run))

    def test_an_already_strict_policy_is_left_alone(self):
        run = self.run_with("all_external_contributors")

        _, out, _ = self.github(run, "--apply")

        self.assertEqual([], self.put(run))
        self.assertNotIn("fork PR approval", out)

    def test_an_unknown_value_is_never_downgraded_and_prints_a_note(self):
        run = self.run_with("everyone_including_bots")

        code, out, _ = self.github(run, "--apply")

        self.assertEqual(0, code)
        self.assertEqual([], self.put(run))
        self.assertEqual("everyone_including_bots", run.fork_approval)
        self.assertIn("Note: fork PR approval policy 'everyone_including_bots'", out)

    def test_a_private_repository_is_skipped_with_a_note_and_never_asked(self):
        run = self.run_with("first_time_contributors")
        run.private = True
        self.github(run, "--apply")

        code, out, err = self.github(run, "--check")

        self.assertEqual(0, code, err)
        self.assertIn("Note: fork PR approval applies to public repositories only", out)
        self.assertNotIn("Actions:", out)
        self.assertEqual([], [c for c in run.calls if any(self.ROUTE in a for a in c)])

    def test_a_422_for_a_private_repository_is_a_note_not_an_error(self):
        run = self.run_with("first_time_contributors")
        # Visibility changed between the repository lookup and the policy read.
        run.fork_approval_error = (FakeGitHub.PRIVATE_ERROR, True)

        code, out, err = self.github(run, "--apply")

        self.assertEqual(0, code, err)
        self.assertIn("Note: fork PR approval applies to public repositories only", out)
        self.assertEqual([], self.put(run))

    def test_a_denied_write_names_admin_rights(self):
        run = self.run_with("first_time_contributors")
        run.fork_approval_error = ("gh: Resource not accessible (HTTP 403)", False)

        code, _, err = self.github(run, "--apply")

        self.assertEqual(2, code)
        self.assertIn("repository admin", err)

    def test_a_denied_read_names_admin_rights(self):
        run = self.run_with("first_time_contributors")
        run.fork_approval_error = ("gh: Not Found (HTTP 404)", True)

        code, _, err = self.github(run)

        self.assertEqual(2, code)
        self.assertIn("fork pull request approval policy", err)
        self.assertIn("repository admin", err)


class CredentialsTest(GitHubTestCase):
    def report(self, secrets, variables=()):
        run = FakeGitHub()
        run.secrets = list(secrets)
        run.variables = list(variables)
        code, out, err = self.github(run)
        return run, code, out, err

    def test_both_app_secrets_count_as_configured(self):
        _, _, out, _ = self.report(["PROJECT_STATUS_APP_ID", "PROJECT_BOARD_APP_PRIVATE_KEY"])
        self.assertIn("Board credential: GitHub App configured", out)

    def test_token_counts_as_configured(self):
        _, _, out, _ = self.report(["PROJECT_BOARD_TOKEN"])
        self.assertIn("Board credential: PROJECT_BOARD_TOKEN configured", out)

    def test_one_app_secret_warns(self):
        _, _, out, _ = self.report(["PROJECT_STATUS_APP_ID"])
        self.assertIn("Warning: only PROJECT_STATUS_APP_ID is set", out)
        self.assertIn("docs/bootstrap.md#board-credentials", out)

    def test_organization_secrets_count_and_a_failure_is_noted(self):
        run = FakeGitHub()
        run.org_secrets = ["PROJECT_BOARD_TOKEN"]
        _, out, _ = self.github(run)
        self.assertIn("Board credential: PROJECT_BOARD_TOKEN configured", out)
        run = FakeGitHub()
        run.org_error = True
        _, out, _ = self.github(run)
        self.assertEqual(out.count("organization-level secrets and variables were not checked"), 1)

    def secret_names(self, secrets=(), org_secrets=(), org_error=False, error=None):
        run = FakeGitHub()
        run.secrets = list(secrets)
        run.org_secrets = list(org_secrets)
        run.org_error = org_error
        if error:
            original = run.__call__

            def failing(argv, cwd=None):
                if list(argv)[:3] == ["gh", "secret", "list"]:
                    raise bootstrap.CommandError(error)
                return original(argv, cwd=cwd)
            return bootstrap_github.read_credential_secrets(REPO, failing)
        return bootstrap_github.read_credential_secrets(REPO, run)

    def test_the_structured_variant_returns_only_the_toolkit_secret_names(self):
        found = self.secret_names(["PROJECT_BOARD_TOKEN", "UNRELATED"],
                                  ["PROJECT_STATUS_APP_ID"])

        self.assertEqual({"PROJECT_BOARD_TOKEN", "PROJECT_STATUS_APP_ID"}, set(found.names))
        self.assertIsNone(found.error)
        self.assertTrue(found.organization_checked)

    def test_the_structured_variant_says_when_organization_secrets_were_not_read(self):
        found = self.secret_names(["PROJECT_BOARD_TOKEN"], org_error=True)

        self.assertEqual(["PROJECT_BOARD_TOKEN"], list(found.names))
        self.assertFalse(found.organization_checked)

    def test_the_structured_variant_carries_an_unreadable_error(self):
        found = self.secret_names(error="HTTP 403: forbidden")

        self.assertEqual("HTTP 403: forbidden", found.error)
        self.assertEqual((), tuple(found.names))

    def test_an_unexpected_secret_list_shape_is_an_unreadable_error(self):
        for reply in ('[{"label": "X"}]', "[1]"):
            with self.subTest(reply=reply):
                found = bootstrap_github.read_credential_secrets(REPO, lambda argv, cwd=None: reply)

                self.assertIsNotNone(found.error)
                self.assertEqual((), tuple(found.names))

    def test_a_malformed_secret_list_has_a_fixed_error_message(self):
        found = bootstrap_github.read_credential_secrets(
            REPO, lambda argv, cwd=None: '[{"label": "X"}]')

        self.assertEqual("the secret list could not be read", found.error)

    def test_a_malformed_organization_reply_is_unreadable_not_an_exception(self):
        replies = ("[]", '{"secrets": [1]}', '{"secrets": [{"label": "x"}]}', '{"secrets": 5}')
        for reply in replies:
            with self.subTest(reply=reply):
                def run(argv, cwd=None, reply=reply):
                    if "organization-secrets?per_page=100" in " ".join(argv):
                        return reply
                    return "[]"
                self.assertIsNone(bootstrap_github.organization_names(REPO, "secrets", run))
                found = bootstrap_github.read_credential_secrets(REPO, run)
                self.assertFalse(found.organization_checked)

    def test_a_malformed_variable_list_is_a_warning_not_an_exception(self):
        for reply in ('{"name": "X"}', "[1]", '[{"label": "X"}]'):
            with self.subTest(reply=reply):
                def run(argv, cwd=None, reply=reply):
                    return reply if list(argv)[:3] == ["gh", "variable", "list"] else "[]"
                out = bootstrap_github.report_credentials(REPO, run)
                self.assertTrue(any(line.startswith("Warning: cannot read variable names")
                                    for line in out), out)

    def test_an_unreadable_secret_list_says_organization_secrets_were_not_checked(self):
        found = self.secret_names(error="HTTP 403: forbidden")

        self.assertFalse(found.organization_checked)

    def lines(self, secrets=(), variables=(), org_error=False, error=None):
        run = FakeGitHub()
        run.secrets = list(secrets)
        run.variables = list(variables)
        run.org_error = org_error
        if error:
            original = run.__call__

            def failing(argv, cwd=None):
                if list(argv)[:3] == ["gh", "secret", "list"]:
                    raise bootstrap.CommandError(error)
                return original(argv, cwd=cwd)
            return bootstrap_github.report_credentials(REPO, failing)
        return bootstrap_github.report_credentials(REPO, run)

    def test_the_human_lines_for_each_credential_state_are_pinned(self):
        guide = "docs/bootstrap.md#board-credentials"
        not_checked = ("Note: organization-level secrets and variables were not checked "
                       "(not readable, or the repository is not in an organization)")
        cases = {
            "token": (dict(secrets=["PROJECT_BOARD_TOKEN"]),
                      ["Board credential: PROJECT_BOARD_TOKEN configured"]),
            "app": (dict(secrets=["PROJECT_STATUS_APP_ID", "PROJECT_BOARD_APP_PRIVATE_KEY"]),
                    ["Board credential: GitHub App configured"]),
            "auto apply set": (dict(secrets=["PROJECT_BOARD_TOKEN"],
                                    variables=["PHASE_SYNC_AUTO_APPLY"]),
                               ["Board credential: PROJECT_BOARD_TOKEN configured",
                                "PHASE_SYNC_AUTO_APPLY: set "
                                "(Phase issues sync without a dry-run review)"]),
            "half app": (dict(secrets=["PROJECT_STATUS_APP_ID"]),
                         [f"Board credential: not configured; board sync is skipped until it is "
                          f"(see {guide})",
                          "Warning: only PROJECT_STATUS_APP_ID is set; the GitHub App needs both "
                          f"PROJECT_STATUS_APP_ID and PROJECT_BOARD_APP_PRIVATE_KEY (see {guide})"]),
            "none": (dict(), [f"Board credential: not configured; board sync is skipped until "
                              f"it is (see {guide})"]),
            "organization unreadable": (dict(secrets=["PROJECT_BOARD_TOKEN"], org_error=True),
                                        [not_checked,
                                         "Board credential: PROJECT_BOARD_TOKEN configured"]),
            "unreadable": (dict(error="HTTP 403: forbidden"),
                           ["Warning: cannot read secret names (HTTP 403: forbidden)"]),
        }
        for name, (kwargs, expected) in cases.items():
            with self.subTest(case=name):
                self.assertEqual(expected, self.lines(**kwargs))

    def test_nothing_configured_points_to_the_guide(self):
        _, _, out, _ = self.report([])
        self.assertIn("Board credential: not configured", out)
        self.assertIn("docs/bootstrap.md#board-credentials", out)

    def test_auto_apply_variable_is_reported_only_when_set(self):
        _, _, out, _ = self.report([], ["PHASE_SYNC_AUTO_APPLY"])
        self.assertIn(
            "PHASE_SYNC_AUTO_APPLY: set (Phase issues sync without a dry-run review)", out)
        _, _, out, _ = self.report([])
        self.assertNotIn("PHASE_SYNC_AUTO_APPLY", out)

    def test_roadmap_auto_apply_variable_is_reported_only_when_set(self):
        line = ("ROADMAP_SYNC_AUTO_APPLY: set "
                "(the roadmap sync applies on merge unless its value is false in any case; "
                "any other value except true fails the push run)")
        _, _, out, _ = self.report([], ["ROADMAP_SYNC_AUTO_APPLY"])
        self.assertIn(line, out)
        self.assertNotIn("PHASE_SYNC_AUTO_APPLY", out)
        _, _, out, _ = self.report([])
        self.assertNotIn("ROADMAP_SYNC_AUTO_APPLY", out)

    def test_missing_credentials_are_not_drift_and_values_are_never_read(self):
        run = FakeGitHub()
        self.github(run, "--apply")
        code, out, _ = self.github(run, "--check")
        self.assertEqual(code, 0)
        self.assertIn("not configured", out)
        for call in run.calls:
            if call[:2] == ["gh", "secret"]:
                self.assertEqual(call[2], "list")
                self.assertIn("name", call[call.index("--json") + 1])


APP_ID = "PROJECT_STATUS_APP_ID"
APP_KEY = "PROJECT_BOARD_APP_PRIVATE_KEY"
TOKEN = "PROJECT_BOARD_TOKEN"
APP_LINK = ("https://github.com/organizations/acme/settings/apps/new?name=widgets%20board"
            "&url=https://github.com/acme/widgets&public=false&webhook_active=false"
            "&issues=read&organization_projects=write")
RECOMMENDED = (f"Recommended: a GitHub App for this organization board: {APP_LINK} "
               "(see docs/bootstrap.md#board-credentials)")
UNUSED_TOKEN = ("Note: PROJECT_BOARD_TOKEN is unused (the GitHub App is used); "
                "revoke the token, then delete the secret")
APP_ON_PERSONAL = ("Warning: a GitHub App cannot reach a board owned by a personal account, and "
                   "its secrets take precedence over PROJECT_BOARD_TOKEN, so board sync fails; "
                   "delete the App secrets (see docs/bootstrap.md#board-credentials)")


class OwnerTypeTest(unittest.TestCase):
    def test_it_reads_the_owner_kind_with_one_gh_api_call(self):
        run = FakeGitHub(owner_type="User")

        self.assertEqual("User", bootstrap_github.read_owner_type("acme", run))
        self.assertEqual([["gh", "api", "users/acme", "--jq", ".type"]], run.calls)

    def test_it_returns_organization(self):
        self.assertEqual(
            "Organization", bootstrap_github.read_owner_type("acme", FakeGitHub()))

    def test_a_login_that_is_not_a_valid_owner_is_unknown_without_calling_gh(self):
        for owner in ("", "-acme", "ac me", "acme/widgets", "../user", "a" * 40, "acme\n"):
            with self.subTest(owner=owner):
                run = FakeGitHub()

                self.assertIsNone(bootstrap_github.read_owner_type(owner, run))
                self.assertEqual([], run.calls)

    def test_a_failed_call_or_another_value_is_unknown(self):
        failing = FakeGitHub()
        failing.owner_type_error = True
        self.assertIsNone(bootstrap_github.read_owner_type("acme", failing))
        self.assertIsNone(bootstrap_github.read_owner_type("acme", FakeGitHub(owner_type="Bot")))
        self.assertIsNone(bootstrap_github.read_owner_type("acme", lambda argv, cwd=None: ""))


class AppNameTest(unittest.TestCase):
    def test_it_appends_board_to_the_project_name(self):
        self.assertEqual("widgets board", bootstrap_github.app_name("widgets"))

    def test_other_characters_are_removed_and_the_result_is_trimmed(self):
        self.assertEqual("My app_1-x board", bootstrap_github.app_name("  My app_1-x!\u00e9/ "))

    def test_it_is_cut_to_28_characters_before_board_is_appended(self):
        name = bootstrap_github.app_name("a" * 40)

        self.assertEqual("a" * 28 + " board", name)
        self.assertEqual(34, len(name))

    def test_the_cut_is_trimmed_before_board_is_appended(self):
        self.assertEqual("a" * 27 + " board", bootstrap_github.app_name("a" * 27 + " bbb"))

    def test_nothing_left_gives_board(self):
        self.assertEqual("board", bootstrap_github.app_name("\u00e9!?"))
        self.assertEqual("board", bootstrap_github.app_name(""))


class AppRegistrationUrlTest(unittest.TestCase):
    def test_the_link_has_exactly_the_documented_form(self):
        self.assertEqual(
            APP_LINK, bootstrap_github.app_registration_url("acme", "widgets", REPO))

    def test_every_value_is_url_encoded_and_metadata_is_not_asked_for(self):
        link = bootstrap_github.app_registration_url("a b", "a b", "a b/c&d#e")

        self.assertTrue(link.startswith("https://github.com/organizations/a%20b/settings/"), link)
        self.assertIn("name=a%20b%20board&url=https://github.com/a%20b/c%26d%23e&public=", link)
        self.assertNotIn("metadata", link)


class OwnerAwareCredentialLinesTest(GitHubTestCase):
    def lines(self, owner_type, secrets, project_name="widgets"):
        run = FakeGitHub()
        run.secrets = list(secrets)
        return bootstrap_github.report_credentials(REPO, run, owner_type, project_name)

    def test_organization_with_none_or_a_token_gets_the_recommendation_after_the_credential(self):
        for secrets in ([], [TOKEN]):
            with self.subTest(secrets=secrets):
                lines = self.lines("Organization", secrets)

                index = next(i for i, line in enumerate(lines)
                             if line.startswith("Board credential:"))
                self.assertEqual(RECOMMENDED, lines[index + 1])
                self.assertEqual(1, sum(line.startswith("Recommended:") for line in lines))

    def test_organization_with_the_app_has_no_extra_line(self):
        lines = self.lines("Organization", [APP_ID, APP_KEY])

        self.assertEqual(["Board credential: GitHub App configured"], lines)

    def test_organization_with_both_notes_that_the_token_is_unused(self):
        lines = self.lines("Organization", [APP_ID, APP_KEY, TOKEN])

        self.assertEqual(["Board credential: GitHub App configured", UNUSED_TOKEN], lines)

    def test_a_personal_account_with_the_app_or_both_gets_the_warning(self):
        for secrets in ([APP_ID, APP_KEY], [APP_ID, APP_KEY, TOKEN]):
            with self.subTest(secrets=secrets):
                lines = self.lines("User", secrets)

                self.assertEqual("Board credential: GitHub App configured", lines[0])
                self.assertEqual(APP_ON_PERSONAL, lines[1])

    def test_a_personal_account_with_none_or_a_token_has_no_extra_line(self):
        self.assertEqual(1, len(self.lines("User", [])))
        self.assertEqual(["Board credential: PROJECT_BOARD_TOKEN configured"],
                         self.lines("User", [TOKEN]))

    def test_an_unknown_owner_kind_adds_nothing(self):
        for secrets in ([], [TOKEN], [APP_ID, APP_KEY], [APP_ID, APP_KEY, TOKEN]):
            with self.subTest(secrets=secrets):
                lines = self.lines(None, secrets)

                self.assertEqual(1, sum(line.startswith("Board credential:") for line in lines))
                self.assertFalse(any(line.startswith(("Recommended:", "Warning:", "Note:"))
                                     for line in lines), lines)

    def test_one_app_secret_gets_no_recommendation(self):
        lines = self.lines("Organization", [APP_ID])

        self.assertFalse(any(line.startswith("Recommended:") for line in lines), lines)

    def test_an_unreadable_secret_list_gets_no_recommendation(self):
        run = FakeGitHub()

        def failing(argv, cwd=None):
            if list(argv)[:3] == ["gh", "secret", "list"]:
                raise bootstrap.CommandError("HTTP 403: forbidden")
            return run(argv, cwd=cwd)

        lines = bootstrap_github.report_credentials(REPO, failing, "Organization", "widgets")

        self.assertFalse(any(line.startswith("Recommended:") for line in lines), lines)

    def test_run_github_prints_the_line_with_the_boards_owner_kind_and_reads_it_once(self):
        run = FakeGitHub(owner_type="Organization")

        code, out, _ = self.github(run)

        self.assertEqual(0, code)
        self.assertIn(RECOMMENDED, out.splitlines())
        self.assertFalse(any(call[:3] == ["gh", "api", "users/acme"] for call in run.calls),
                         "the board query's __typename is the owner kind")

    def test_run_github_warns_for_a_personal_board_with_the_app(self):
        run = FakeGitHub(owner_type="User")
        run.secrets = [APP_ID, APP_KEY]

        _, out, _ = self.github(run)

        self.assertIn(APP_ON_PERSONAL, out.splitlines())

    def test_check_exit_codes_are_unchanged_by_the_new_lines(self):
        for owner_type, secrets in (("Organization", []), ("Organization", [APP_ID, APP_KEY, TOKEN]),
                                    ("User", [APP_ID, APP_KEY])):
            with self.subTest(owner_type=owner_type, secrets=secrets):
                run = FakeGitHub(owner_type=owner_type)
                run.secrets = secrets
                self.github(run, "--apply")

                code, _, _ = self.github(run, "--check")

                self.assertEqual(0, code)


CREATE_EPICS = "Views: create view Epics (board, Epics by roadmap order)"
CREATE_PHASES = "Views: create view Phases (table, Phase issues grouped by parent Epic)"
DELETE_DEFAULT = "Views: delete GitHub's default view View 1"
DRAG_NOTE = "Note: drag the Epics view to the first tab of the board so the board opens on it."
view = FakeGitHub.view
default_view = view("View 1")  # the view a new board starts with


class ViewsTestCase(GitHubTestCase):
    def synced(self, views, owner_type="Organization"):
        """A board whose every other setting is applied, with `views` as its views."""
        run = FakeGitHub(owner_type=owner_type)
        run.add_builtin_fields()
        self.github(run, "--apply")
        run.board["views"] = list(views)
        for log in (run.calls, run.writes, run.area_log, run.view_events, run.view_requests,
                    run.deleted_views):
            log.clear()
        run.board_reads = 0
        return run

    @staticmethod
    def view_lines(out):
        return [line for line in out.splitlines() if line.startswith("Views: ")]

    @staticmethod
    def names(run):
        return [v["name"] for v in run.board["views"]]

    def body(self, run, name):
        return next(body for _, body in run.view_requests if body["name"] == name)


class ViewStatesTest(ViewsTestCase):
    """One test per row of the "View states" table in data-model.md."""

    def test_a_fresh_board_plans_both_creates_and_the_delete_and_no_note(self):
        run = self.synced([default_view])
        code, out, _ = self.github(run)
        self.assertEqual(0, code)
        self.assertEqual([CREATE_EPICS, CREATE_PHASES, DELETE_DEFAULT], self.view_lines(out))
        self.assertNotIn("Note: drag", out)
        self.assertEqual([], run.writes)

    def test_a_board_stopped_after_epics_plans_phases_and_the_delete(self):
        epics = view("Epics", "BOARD_LAYOUT", "label:Epic", sorts=1, vertical=1)
        run = self.synced([default_view, epics])
        _, out, _ = self.github(run)
        self.assertEqual([CREATE_PHASES, DELETE_DEFAULT], self.view_lines(out))
        self.assertNotIn("Note: drag", out)

    def test_a_board_with_only_the_delete_left_plans_just_the_delete(self):
        run = self.synced([default_view, view("Epics", "BOARD_LAYOUT"), view("Phases")])
        _, out, _ = self.github(run)
        self.assertEqual([DELETE_DEFAULT], self.view_lines(out))
        self.assertNotIn("Note: drag", out)

    def test_both_views_present_with_epics_first_plans_nothing_and_no_note(self):
        run = self.synced([view("Epics", "BOARD_LAYOUT"), view("Phases")])
        for mode in ((), ("--check",), ("--apply",)):
            code, out, _ = self.github(run, *mode)
            self.assertEqual(0, code)
            self.assertEqual([], self.view_lines(out))
            self.assertNotIn("Note: drag", out)
        self.assertEqual([], run.writes)

    def test_an_existing_epics_never_gets_the_note_and_phases_is_created_if_missing(self):
        # The API lists views in creation order, not tab order, so the tab position of an
        # existing Epics cannot be read: no note in any mode.
        mine = view("Mine", "BOARD_LAYOUT", "is:open")
        for mode in ((), ("--check",), ("--apply",)):
            run = self.synced([mine, view("Epics", "BOARD_LAYOUT")])
            _, out, _ = self.github(run, *mode)
            self.assertEqual([CREATE_PHASES], self.view_lines(out), mode)
            self.assertNotIn("Note: drag", out, mode)
            run = self.synced([mine, view("Epics", "BOARD_LAYOUT"), view("Phases")])
            _, out, _ = self.github(run, *mode)
            self.assertEqual([], self.view_lines(out), mode)
            self.assertNotIn("Note: drag", out, mode)

    def test_adopter_views_without_epics_get_the_creates_and_the_note_only_after_the_apply(self):
        mine = view("Mine", "BOARD_LAYOUT", "is:open")
        run = self.synced([mine])
        _, out, _ = self.github(run)
        self.assertEqual([CREATE_EPICS, CREATE_PHASES], self.view_lines(out))
        self.assertNotIn("Note: drag", out)
        _, out, _ = self.github(run, "--apply")
        self.assertEqual(1, out.count(DRAG_NOTE))
        self.assertGreater(out.index(DRAG_NOTE), out.index("Applied 2 change(s)."))
        self.assertEqual(["Mine", "Epics", "Phases"], self.names(run))
        self.assertEqual(mine, run.board["views"][0])

    def test_the_note_is_printed_when_the_delete_still_leaves_epics_behind_another_view(self):
        run = self.synced([default_view, view("Phases")])
        _, out, _ = self.github(run)
        self.assertEqual([CREATE_EPICS, DELETE_DEFAULT], self.view_lines(out))
        self.assertNotIn("Note: drag", out)
        _, out, _ = self.github(run, "--apply")
        self.assertEqual(["Phases", "Epics"], self.names(run))
        self.assertEqual(1, out.count(DRAG_NOTE))
        self.assertGreater(out.index(DRAG_NOTE), out.index("Applied 2 change(s)."))

    def test_an_existing_epics_gets_no_note_even_with_another_view_before_it(self):
        for mode in ((), ("--check",), ("--apply",)):
            run = self.synced([default_view, view("Phases"), view("Epics", "BOARD_LAYOUT")])
            code, out, _ = self.github(run, *mode)
            self.assertEqual([DELETE_DEFAULT], self.view_lines(out), mode)
            self.assertNotIn("Note: drag", out, mode)
            self.assertEqual(1 if mode == ("--check",) else 0, code, mode)

    def test_the_note_is_never_printed_when_the_apply_leaves_epics_first(self):
        boards = [[default_view], [default_view, view("Epics", "BOARD_LAYOUT")]]
        for views in boards:
            for mode in ((), ("--check",), ("--apply",)):
                run = self.synced(views)
                _, out, _ = self.github(run, *mode)
                self.assertNotIn("Note: drag", out, (self.names(run), mode))


class ViewBodiesTest(ViewsTestCase):
    def apply_fresh(self, owner_type="Organization"):
        run = self.synced([default_view], owner_type)
        self.github(run, "--apply")
        return run

    def test_the_epics_create_body(self):
        run = self.apply_fresh()
        self.assertEqual({
            "name": "Epics", "layout": "board", "filter": "label:Epic",
            "visible_fields": [run.field_id("Title"), run.field_id("Assignees"),
                               run.field_id("Sub-issues progress")],
            "sort_by": [[run.field_id("Roadmap order"), "asc"]],
            "vertical_group_by": [run.field_id("Status")],
        }, self.body(run, "Epics"))

    def test_the_phases_create_body(self):
        run = self.apply_fresh()
        self.assertEqual({
            "name": "Phases", "layout": "table", "filter": "label:Story",
            "visible_fields": [run.field_id("Title"), run.field_id("Assignees"),
                               run.field_id("Status"), run.field_id("Linked pull requests")],
            "group_by": [run.field_id("Parent issue")],
        }, self.body(run, "Phases"))

    def test_an_organization_owner_uses_the_orgs_path_and_a_user_owner_the_users_path(self):
        for owner_type, kind in (("Organization", "orgs"), ("User", "users")):
            run = self.apply_fresh(owner_type)
            self.assertEqual([f"{kind}/acme/projectsV2/3/views"] * 2,
                             [path for path, _ in run.view_requests], owner_type)

    def test_the_views_are_created_with_a_post_and_a_body_file(self):
        run = self.apply_fresh()
        posts = [call for call in run.writes if any("/views" in arg for arg in call)]
        self.assertEqual(2, len(posts))
        for call in posts:
            self.assertEqual(["gh", "api", "-X", "POST"], call[:4])
            self.assertIn("--input", call)

    def test_the_delete_comes_after_both_creates(self):
        run = self.apply_fresh()
        self.assertEqual([("create", "Epics"), ("create", "Phases"), ("delete", "View 1")],
                         run.view_events)
        self.assertEqual(["Epics", "Phases"], self.names(run))

    def test_a_second_apply_changes_nothing_and_creates_no_duplicate(self):
        run = self.apply_fresh()
        run.writes.clear()
        code, out, _ = self.github(run, "--apply")
        self.assertEqual(0, code)
        self.assertEqual([], run.writes)
        self.assertEqual(["Epics", "Phases"], self.names(run))
        self.assertEqual(0, self.github(run, "--check")[0])


class DeleteRuleTest(ViewsTestCase):
    def assert_kept(self, default, others=()):
        run = self.synced([default, *others])
        _, out, _ = self.github(run, "--apply")
        self.assertNotIn(DELETE_DEFAULT, out)
        self.assertEqual([], run.deleted_views)
        self.assertEqual(default["name"], self.names(run)[0])
        self.assertIn(default, run.board["views"])

    def test_a_view_that_is_not_the_untouched_default_is_never_deleted(self):
        default = default_view
        for label, changed in (
            ("name", {**default, "name": "Renamed"}),
            ("layout", {**default, "layout": "BOARD_LAYOUT"}),
            ("filter", {**default, "filter": "is:open"}),
            ("sort", {**default, "sortByFields": {"totalCount": 1}}),
            ("grouping", {**default, "groupByFields": {"totalCount": 1}}),
            ("column grouping", {**default, "verticalGroupByFields": {"totalCount": 1}}),
        ):
            with self.subTest(label):
                self.assert_kept(changed)

    def test_the_default_view_is_kept_while_another_view_of_the_adopter_exists(self):
        self.assert_kept(default_view, [view("Mine", "BOARD_LAYOUT")])

    def test_an_empty_or_null_filter_is_still_the_default_view(self):
        for filter_value in (None, ""):
            run = self.synced([view("View 1", "TABLE_LAYOUT", filter_value)])
            self.github(run, "--apply")
            self.assertEqual(["Epics", "Phases"], self.names(run), repr(filter_value))

    def test_toolkit_views_are_recognised_ignoring_case_before_the_delete(self):
        run = self.synced([default_view, view("epics", "BOARD_LAYOUT"), view("PHASES")])
        _, out, _ = self.github(run, "--apply")
        self.assertEqual([DELETE_DEFAULT], self.view_lines(out))
        self.assertEqual(["epics", "PHASES"], self.names(run))
        self.assertEqual([], run.view_requests)


class SameNameViewTest(ViewsTestCase):
    def test_names_match_ignoring_case_so_nothing_is_created(self):
        run = self.synced([view("epics", "BOARD_LAYOUT"), view("PHASES")])
        code, out, _ = self.github(run, "--check")
        self.assertEqual(0, code)
        self.assertEqual([], self.view_lines(out))

    def test_an_existing_same_name_view_is_never_changed_duplicated_or_deleted(self):
        # Guard: the views are recognised by name only. A `Phases` kanban board of the adopter's
        # own stays exactly as it is, whatever its layout, filter or grouping.
        kanban = view("Phases", "BOARD_LAYOUT", "is:open", sorts=1, vertical=1)
        epics = view("Epics", "TABLE_LAYOUT", "assignee:@me", groups=1)
        run = self.synced([kanban, epics])
        before = copy.deepcopy(run.board["views"])
        code, out, _ = self.github(run, "--check")
        self.assertEqual(0, code)
        self.assertEqual([], self.view_lines(out))
        code, out, _ = self.github(run, "--apply")
        self.assertEqual(0, code)
        self.assertEqual([], run.writes)
        self.assertEqual(before, run.board["views"])
        self.assertEqual([], run.view_requests)

    def test_a_same_name_view_is_left_alone_while_the_missing_one_is_created(self):
        kanban = view("Phases", "BOARD_LAYOUT", "is:open", sorts=1, vertical=1)
        run = self.synced([default_view, kanban])
        self.github(run, "--apply")
        self.assertEqual([("create", "Epics"), ("delete", "View 1")], run.view_events)
        self.assertEqual(["Phases", "Epics"], self.names(run))
        self.assertEqual(kanban, run.board["views"][0])


class ViewsRunTest(ViewsTestCase):
    def test_views_are_applied_after_labels_board_ruleset_and_actions(self):
        run = FakeGitHub()
        run.add_builtin_fields()
        run.board["views"] = [default_view]
        run.fork_approval = "first_time_contributors"
        self.github(run, "--apply")
        collapsed = [area for index, area in enumerate(run.area_log)
                     if index == 0 or area != run.area_log[index - 1]]
        self.assertEqual(["Labels", "Board", "Ruleset", "Actions", "Views"], collapsed)

    def test_a_refused_create_names_views_and_hints_the_project_scope(self):
        run = FakeGitHub()
        run.add_builtin_fields()
        run.board["views"] = [default_view]
        run.fork_approval = "first_time_contributors"
        run.view_create_error = "Your token has not been granted the required scopes (HTTP 403)"
        code, _, err = self.github(run, "--apply")
        self.assertEqual(2, code)
        self.assertIn("Applied completely: Labels, Board, Ruleset, Actions; failed: Views: ", err)
        self.assertIn("(run `gh auth refresh -s project`)", err)
        self.assertEqual(7, len(run.labels))
        self.assertTrue(run.rulesets)
        self.assertEqual("all_external_contributors", run.fork_approval)
        self.assertEqual(["View 1"], self.names(run))

    def test_a_refused_delete_also_names_views_with_the_hint(self):
        run = self.synced([default_view])
        run.fail_mutation = "deleteProjectV2View"
        code, _, err = self.github(run, "--apply")
        self.assertEqual(2, code)
        self.assertIn("failed: Views: ", err)
        self.assertIn("(run `gh auth refresh -s project`)", err)
        self.assertEqual(["View 1", "Epics", "Phases"], self.names(run))

    def test_a_note_collected_before_a_failed_view_action_still_reaches_the_adopter(self):
        run = self.synced([default_view])
        run.board["fields"] = [f for f in run.board["fields"] if f["name"] != "Parent issue"]
        run.fail_mutation = "deleteProjectV2View"
        code, _, err = self.github(run, "--apply")
        self.assertEqual(2, code)
        self.assertIn("failed: Views: ", err)
        self.assertIn('Note: the Phases view was created without "Parent issue" grouping; '
                      "add it in the view's settings.", err)
        self.assertEqual(["View 1", "Epics", "Phases"], self.names(run))

    def test_the_drag_note_survives_a_failure_after_epics_was_created(self):
        run = self.synced([view("Mine")])
        run.view_create_error = "Validation Failed (HTTP 422)"
        run.view_create_only = "Phases"
        code, _, err = self.github(run, "--apply")
        self.assertEqual(2, code)
        self.assertIn("failed: Views: ", err)
        self.assertEqual(["Mine", "Epics"], self.names(run))
        self.assertEqual(1, err.count(DRAG_NOTE))

    def test_the_drag_note_survives_a_failed_delete_after_epics_was_created(self):
        run = self.synced([default_view, view("Phases")])
        run.fail_mutation = "deleteProjectV2View"
        code, _, err = self.github(run, "--apply")
        self.assertEqual(2, code)
        self.assertEqual(1, err.count(DRAG_NOTE))

    def test_a_board_reply_without_views_is_an_error(self):
        run = FakeGitHub()
        run.views_missing = True
        for mode in ((), ("--check",), ("--apply",)):
            code, _, err = self.github(run, *mode)
            self.assertEqual(2, code, mode)
            self.assertIn("the board's views were not returned", err)

    def test_an_owner_that_is_neither_user_nor_organization_is_an_error(self):
        run = FakeGitHub(owner_type="Bot")
        run.board["views"] = [default_view]
        code, _, err = self.github(run, "--apply")
        self.assertEqual(2, code)
        self.assertIn("the board owner type is Bot; expected User or Organization", err)
        self.assertEqual([], run.view_requests)

    def test_a_missing_owner_type_is_named_as_missing(self):
        run = FakeGitHub(owner_type=None)
        run.board["views"] = [default_view]
        code, _, err = self.github(run, "--apply")
        self.assertEqual(2, code)
        self.assertIn("the board owner type is missing; expected User or Organization", err)

    def test_a_failure_without_notes_ends_the_message_without_a_period(self):
        run = self.synced([default_view])
        run.fail_mutation = "deleteProjectV2View"
        code, _, err = self.github(run, "--apply")
        self.assertEqual(2, code)
        self.assertIn("it only changes what still differs)", err)
        self.assertNotIn("still differs).", err)

    def test_field_ids_are_read_again_before_the_creates(self):
        # No Status and no Roadmap order field: the Board area creates both in the same apply,
        # and the fake refuses a view that names a field id it does not know.
        run = FakeGitHub()
        run.add_builtin_fields()
        run.board["fields"] = [f for f in run.board["fields"] if f["name"] != "Status"]
        run.board["views"] = [default_view]
        code, _, _ = self.github(run, "--apply")
        self.assertEqual(0, code)
        self.assertEqual(2, run.board_reads)
        epics = self.body(run, "Epics")
        self.assertEqual([[run.field_id("Roadmap order"), "asc"]], epics["sort_by"])
        self.assertEqual([run.field_id("Status")], epics["vertical_group_by"])
        self.assertEqual(["Epics", "Phases"], self.names(run))

    def test_a_preview_reads_the_board_once(self):
        run = self.synced([default_view])
        self.github(run)
        self.assertEqual(1, run.board_reads)

    def test_a_missing_grouping_field_is_left_out_and_noted_once_after_the_apply(self):
        run = self.synced([default_view])
        run.board["fields"] = [f for f in run.board["fields"] if f["name"] != "Parent issue"]
        _, preview, _ = self.github(run)
        self.assertNotIn("Note: the Phases view", preview)
        code, out, _ = self.github(run, "--apply")
        self.assertEqual(0, code)
        note = ('Note: the Phases view was created without "Parent issue" grouping; '
                "add it in the view's settings.")
        self.assertEqual(1, out.count(note))
        self.assertGreater(out.index(note), out.index("Applied 3 change(s)."))
        self.assertNotIn("group_by", self.body(run, "Phases"))
        self.assertEqual(["Epics", "Phases"], self.names(run))
        code, out, _ = self.github(run, "--check")
        self.assertEqual(0, code)
        self.assertNotIn("Note: the Phases view", out)

    def test_a_missing_column_field_is_left_out_and_noted_with_its_view(self):
        run = self.synced([default_view])
        run.board["fields"] = [f for f in run.board["fields"]
                               if f["name"] != "Sub-issues progress"]
        _, out, _ = self.github(run, "--apply")
        note = ('Note: the Epics view was created without the "Sub-issues progress" column; '
                "add it in the view's settings.")
        self.assertEqual(1, out.count(note))
        self.assertEqual([run.field_id("Title"), run.field_id("Assignees")],
                         self.body(run, "Epics")["visible_fields"])
        self.assertNotIn("Note: the Phases view", out)

    def test_check_fails_for_a_views_line_and_passes_when_only_the_views_order_differs(self):
        run = self.synced([view("Mine", "BOARD_LAYOUT"), view("Epics", "BOARD_LAYOUT")])
        code, out, _ = self.github(run, "--check")
        self.assertEqual(1, code)
        self.assertEqual([CREATE_PHASES], self.view_lines(out))
        run = self.synced([view("Mine", "BOARD_LAYOUT"), view("Epics", "BOARD_LAYOUT"),
                           view("Phases")])
        code, out, _ = self.github(run, "--check")
        self.assertEqual(0, code)
        self.assertNotIn("Note: drag", out)

    def test_check_no_board_reads_no_views(self):
        run = self.synced([default_view])
        code, out, _ = self.github(run, "--check", "--no-board")
        self.assertEqual(0, code)
        self.assertEqual(0, run.board_reads)
        self.assertEqual([], self.view_lines(out))
        self.assertNotIn("Note: drag", out)


if __name__ == "__main__":
    unittest.main()


SCRIPTS = Path(__file__).resolve().parent
WORKFLOWS = SCRIPTS.parent / ".github" / "workflows"


class BoardWorkflowsTest(unittest.TestCase):
    LINKED = "Pull request linked to issue"
    SUB_ISSUES = "Auto-add sub-issues to project"
    AUTO_ADD = "Auto-add to project"

    def load(self, run):
        return bootstrap_github.load_board_workflows(run, "acme", 3)

    @staticmethod
    def set_enabled(run, name, enabled):
        for workflow in run.workflows:
            if workflow["name"] == name:
                workflow["enabled"] = enabled

    def test_reports_a_disabled_workflow_as_false(self):
        run = FakeGitHub()
        for workflow in run.workflows:
            if workflow["name"] == self.LINKED:
                workflow["enabled"] = False
        self.assertEqual(self.load(run), {self.LINKED: False, self.SUB_ISSUES: True,
                                          self.AUTO_ADD: True})

    def test_reports_a_missing_workflow_as_none_and_ignores_others(self):
        run = FakeGitHub()
        run.workflows = [w for w in run.workflows if w["name"] != self.SUB_ISSUES]
        self.assertEqual(self.load(run), {self.LINKED: True, self.SUB_ISSUES: None,
                                          self.AUTO_ADD: True})

    def test_query_error_gives_all_none(self):
        run = FakeGitHub()
        run.workflow_error = "Your token has not been granted the required scopes"
        self.assertEqual(self.load(run), {self.LINKED: None, self.SUB_ISSUES: None,
                                          self.AUTO_ADD: None})

    def test_bad_json_gives_all_none(self):
        run = FakeGitHub()
        run.workflow_raw = "not json"
        self.assertEqual(self.load(run), {self.LINKED: None, self.SUB_ISSUES: None,
                                          self.AUTO_ADD: None})

    def test_null_project_gives_all_none(self):
        self.assertEqual(self.load(FakeGitHub(board=False)),
                         {self.LINKED: None, self.SUB_ISSUES: None, self.AUTO_ADD: None})

    def test_user_owner_resolves_like_load_board(self):
        run = FakeGitHub(owner_type="User")
        self.assertEqual(self.load(run), {self.LINKED: True, self.SUB_ISSUES: True,
                                          self.AUTO_ADD: True})
        [(query, variables)] = run.workflow_requests
        self.assertIn("workflows(", query)
        self.assertEqual(variables, {"login": "acme", "number": 3})

    def test_owner_that_is_neither_user_nor_organization_gives_all_none(self):
        run = FakeGitHub(owner_type="Bot")
        self.assertEqual(self.load(run), {self.LINKED: None, self.SUB_ISSUES: None,
                                          self.AUTO_ADD: None})

    def test_node_with_enabled_none_gives_none_for_that_name(self):
        run = FakeGitHub()
        run.workflows = [{"name": self.LINKED, "enabled": None},
                         {"name": self.SUB_ISSUES, "enabled": True},
                         {"name": self.AUTO_ADD, "enabled": True}]
        self.assertEqual(self.load(run), {self.LINKED: None, self.SUB_ISSUES: True,
                                          self.AUTO_ADD: True})

    def test_reports_all_three_workflows_enabled_in_one_call(self):
        run = FakeGitHub()
        self.assertEqual(self.load(run), {self.LINKED: True, self.SUB_ISSUES: True,
                                          self.AUTO_ADD: True})
        self.assertEqual(1, len(run.workflow_requests))

    def test_reads_auto_add_off_as_false(self):
        run = FakeGitHub()
        self.set_enabled(run, self.AUTO_ADD, False)
        self.assertIs(self.load(run)[self.AUTO_ADD], False)

    def test_auto_add_enabled_none_is_none_not_the_marker(self):
        run = FakeGitHub()
        self.set_enabled(run, self.AUTO_ADD, None)
        self.assertIsNone(self.load(run)[self.AUTO_ADD])

    def test_auto_add_missing_from_a_successful_read_is_the_not_listed_marker(self):
        run = FakeGitHub()
        run.workflows = [w for w in run.workflows if w["name"] != self.AUTO_ADD]
        result = self.load(run)
        self.assertIs(result[self.AUTO_ADD], bootstrap_github.WORKFLOW_NOT_LISTED)
        self.assertEqual({self.LINKED: True, self.SUB_ISSUES: True},
                         {k: v for k, v in result.items() if k != self.AUTO_ADD})

    def test_a_brand_new_board_list_leaves_only_auto_add_not_listed(self):
        run = FakeGitHub()
        run.workflows = [{"name": name, "enabled": True} for name in PILOT_WORKFLOWS]
        self.assertEqual(self.load(run), {
            self.LINKED: True, self.SUB_ISSUES: True,
            self.AUTO_ADD: bootstrap_github.WORKFLOW_NOT_LISTED})

    def test_linked_missing_from_a_successful_read_stays_none(self):
        run = FakeGitHub()
        run.workflows = [w for w in run.workflows if w["name"] != self.LINKED]
        result = self.load(run)
        self.assertIsNone(result[self.LINKED])
        self.assertIs(result[self.AUTO_ADD], True)

    def test_null_workflows_is_a_read_error_for_every_key(self):
        run = FakeGitHub()
        run.workflow_raw = json.dumps(
            {"data": {"repositoryOwner": {"projectV2": {"workflows": None}}}})
        self.assertEqual(self.load(run), {self.LINKED: None, self.SUB_ISSUES: None,
                                          self.AUTO_ADD: None})

    def test_null_missing_or_non_list_nodes_is_a_read_error_for_every_key(self):
        for workflows in ({"nodes": None}, {}, {"nodes": {"name": self.AUTO_ADD}}, {"nodes": "x"}):
            with self.subTest(workflows=workflows):
                run = FakeGitHub()
                run.workflow_raw = json.dumps(
                    {"data": {"repositoryOwner": {"projectV2": {"workflows": workflows}}}})
                self.assertEqual(self.load(run), {self.LINKED: None, self.SUB_ISSUES: None,
                                                  self.AUTO_ADD: None})

    def test_null_project_is_a_read_error_not_the_marker(self):
        run = FakeGitHub()
        run.workflow_raw = json.dumps({"data": {"repositoryOwner": {"projectV2": None}}})
        self.assertEqual(self.load(run), {self.LINKED: None, self.SUB_ISSUES: None,
                                          self.AUTO_ADD: None})

    def test_auto_add_last_of_twenty_nodes_is_read(self):
        run = FakeGitHub()
        run.workflows = [{"name": f"Other {i}", "enabled": False} for i in range(19)]
        run.workflows.append({"name": self.AUTO_ADD, "enabled": True})
        self.assertEqual(20, len(run.workflows))
        self.assertIs(self.load(run)[self.AUTO_ADD], True)

    def test_a_malformed_node_makes_every_key_none(self):
        run = FakeGitHub()
        run.workflows = [{"name": self.LINKED, "enabled": True}, "not a node"]
        self.assertEqual(self.load(run), {self.LINKED: None, self.SUB_ISSUES: None,
                                          self.AUTO_ADD: None})

    def test_board_query_does_not_read_workflows(self):
        self.assertNotIn("workflows", bootstrap_github.BOARD_QUERY)


class ConstantsTest(unittest.TestCase):
    def test_required_checks_are_the_job_names_of_the_gating_workflows(self):
        names = set()
        for workflow in ("spec-pr-phases", "pr-conventions", "toolkit", "roadmap-gate"):
            text = (WORKFLOWS / f"{workflow}.yml").read_text(encoding="utf-8")
            names |= set(re.findall(r"^    name: (.+)$", text, re.MULTILINE))
        self.assertEqual(set(bootstrap_github.REQUIRED_CHECKS), names)

    @staticmethod
    def strings(node):
        return {
            n.value for n in ast.walk(node)
            if isinstance(n, ast.Constant) and isinstance(n.value, str)
        }

    def labels_used_by(self, script):
        tree = ast.parse((SCRIPTS / script).read_text(encoding="utf-8"))
        found = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id.endswith("_LABELS") for t in node.targets
            ):
                found |= self.strings(node.value)
            elif isinstance(node, ast.Call):
                name = getattr(node.func, "attr", getattr(node.func, "id", ""))
                if name == "update_labels":
                    for keyword in node.keywords:
                        if keyword.arg == "add":
                            found |= self.strings(keyword.value)
                elif name in ("create_issue", "create_if_missing") and len(node.args) > 3:
                    found |= self.strings(node.args[3])
        return found

    def test_labels_cover_the_labels_the_sync_scripts_apply(self):
        used = self.labels_used_by("sync-roadmap-issues.py") | self.labels_used_by(
            "sync-task-issues.py")
        # The extraction must find the labels it is meant to guard.
        self.assertTrue({"Epic", "Story", "Planning", "needs-info", "abandoned"} <= used, used)
        self.assertEqual(used - {name for name, _, _ in bootstrap_github.LABELS}, set())


BIDI, LRM, ZWSP, BOM = chr(0x202E), chr(0x200E), chr(0x200B), chr(0xFEFF)


class EscapingTest(GitHubTestCase):
    """Text read from GitHub is escaped by `run_github` itself, whatever `out` is."""

    HOSTILE = f"A{BIDI}{LRM}{ZWSP}{BOM}\x1b[2K\x85" + chr(0x2028) + "\\x1b"
    SHOWN = "A\\u202e\\u200e\\u200b\\ufeff\\x1b[2K\\x85\\u2028\\\\x1b"

    def test_the_preview_escapes_option_names_and_the_board_url(self):
        run = FakeGitHub(status_options=[self.HOSTILE, "Planned"])
        run.board["url"] = f"https://github.com/orgs/acme/projects/3{BIDI}"

        code, out, _ = self.github(run, "--check")

        self.assertEqual(1, code)
        self.assertFalse(raw_unsafe(out), repr(out))
        self.assertIn(self.SHOWN, out)
        self.assertIn("projects/3\\u202e", out)

    def test_an_injected_out_receives_lines_escaped_once(self):
        run = FakeGitHub(status_options=[self.HOSTILE, "Planned"])
        lines = []
        args = bootstrap.argparse.Namespace(check=True, apply=False, allow_weaken=False)

        bootstrap_github.run_github(args, self.root, run, lambda: ("acme", "widgets"),
                                    out=lines.append)

        shown = "\n".join(lines)
        self.assertFalse(raw_unsafe(shown), repr(shown))
        self.assertIn(self.SHOWN, shown)
        self.assertNotIn("\\\\\\\\x1b", shown)

    def test_a_gh_error_is_escaped_on_stderr(self):
        fake = FakeGitHub()

        def run(argv, cwd=None):
            if list(argv[:3]) == ["gh", "api", "graphql"]:
                raise bootstrap_github.CommandError(f"boom {BIDI} {ZWSP}\x1b[2K \\")
            return fake(argv, cwd=cwd)

        code, _, err = self.github(run)

        self.assertEqual(2, code)
        self.assertFalse(raw_unsafe(err), repr(err))
        self.assertIn("boom \\u202e \\u200b\\x1b[2K \\\\", err)

    def test_the_create_board_command_quotes_the_name_for_the_shell(self):
        name = 'a"$(touch x)'
        (self.root / "project-context.toml").write_text(
            CONTEXT.format(approvals=1).replace('name = "widgets"',
                                                'name = "a\\"$(touch x)"'))

        code, _, err = self.github(FakeGitHub(board=False))

        self.assertEqual(2, code)
        self.assertIn("gh project create --owner acme --title " + shlex.quote(name), err)
        self.assertNotIn('--title "', err)

    def test_a_line_feed_in_gh_output_does_not_start_a_new_line_of_the_message(self):
        def run(argv, cwd=None):
            return "x\nApplied 3 change(s)."

        with self.assertRaises(ValueError) as raised:
            bootstrap_github.gh_json(run, ["gh", "api", "user"])

        message = bootstrap_github.display_text.error_text(raised.exception)
        self.assertEqual(1, len(message.splitlines()), message)

    def test_a_line_feed_in_a_quoted_github_value_is_shown_on_one_line(self):
        shown = bootstrap_github.display_text.quoted_line("Planned\nApplied 3 change(s).")

        self.assertEqual(1, len(shown.splitlines()), shown)
        self.assertTrue(shown.startswith("'Planned") and shown.endswith("change(s).'"))

    def test_a_line_feed_in_an_unknown_fork_policy_stays_on_its_note_line(self):
        run = FakeGitHub()
        run.fork_approval = "weird\nApplied 3 change(s)."

        code, out, _ = self.github(run, "--check")

        self.assertFalse(any(line.startswith("Applied 3") for line in out.splitlines()), out)
        self.assertIn("fork PR approval policy 'weird" + chr(0x23CE), out)

    def test_a_line_feed_in_gh_project_create_output_stays_on_one_line(self):
        err = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
            code = bootstrap.main(
                ["init", "--owner", "acme", "--create-board",
                 "--required-approvals", "1"], root=self.root,
                run=lambda argv, cwd=None: "x\nApplied 3 change(s).", is_tty=False)

        self.assertEqual(1, code)
        self.assertEqual(1, len(err.getvalue().strip().splitlines()), err.getvalue())


        # Escaping would double the backslash, so the printed command would not run as shown.
        (self.root / "project-context.toml").write_text(
            CONTEXT.format(approvals=1).replace('name = "widgets"', 'name = "wid\\\\gets"'))

        code, _, err = self.github(FakeGitHub(board=False))

        self.assertEqual(2, code)
        self.assertNotIn("--title", err)
        self.assertNotIn("wid\\\\gets", err)
        self.assertIn("run `gh project create` by hand", err)
