"""Guards the trust boundary of .github/workflows/pr-blast-radius.yml (research R2 and R11).

Each guard is a function from the workflow text to a list of problems. The real workflow must
have none; a second set of tests breaks a copy of the workflow one rule at a time and checks that
the matching guard reports it, so no guard can pass without checking anything.
"""

import re
import sys
import tomllib
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import blast_radius  # noqa: E402
import pr_blast_radius  # noqa: E402
import project_context  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = ROOT / ".github/workflows/pr-blast-radius.yml"

TRIGGER_TYPES = ["opened", "reopened", "synchronize", "ready_for_review"]
PERMISSIONS = ["contents: read", "issues: read", "pull-requests: write"]
EXPRESSION = re.compile(r"\$\{\{(.*?)\}\}")
CHECKOUT_PIN = re.compile(r"^actions/checkout@[0-9a-f]{40}$")
SCRIPT_PATH = re.compile(r"scripts/[\w.-]+\.py")
FORBIDDEN_TEXT = ("head.sha", "head.ref", "refs/pull/", "merge_commit_sha")
FORBIDDEN_ACTIONS = ("cache", "artifact")

# `-I` leaves the working directory and user site out of the import path; unchecked hash-based
# bytecode is not trusted.
PYTHON = "python3 -I --check-hash-based-pycs always"
MAIN_COMMAND = f'{PYTHON} scripts/pr_blast_radius.py "$PR_NUMBER" --apply'
CLEANUP_COMMAND = f'{PYTHON} scripts/pr_blast_radius.py "$PR_NUMBER" --not-rated'
CLEANUP_CONDITION = "failure() || cancelled()"


def code_lines(text):
    """The lines that are not whole-line comments."""
    return [line for line in text.splitlines() if not line.lstrip().startswith("#")]


def indent_of(line):
    return len(line) - len(line.lstrip(" "))


def top_level_block(text, key):
    """The lines under a top-level `key:` (indented deeper), or None when the key is missing."""
    lines = code_lines(text)
    for index, line in enumerate(lines):
        if line.rstrip() == f"{key}:":
            block = []
            for follower in lines[index + 1:]:
                if follower.strip() and indent_of(follower) == 0:
                    break
                if follower.strip():
                    block.append(follower)
            return block
    return None


def split_steps(text):
    """Each step of the job as a list of its code lines (a step starts at `      - `)."""
    steps = []
    lines = code_lines(text)
    if "    steps:" not in lines:
        return steps
    for line in lines[lines.index("    steps:") + 1:]:
        if re.match(r"^      - ", line):
            steps.append([line])
        elif steps and (indent_of(line) >= 8 or not line.strip()):
            steps[-1].append(line)
        elif steps and indent_of(line) < 6 and line.strip():
            break
    return steps


def run_text(step):
    """The text of a step's `run:` value, or None when the step has no `run:`."""
    for index, line in enumerate(step):
        match = re.match(r"^(\s+)(?:- )?run:\s*(.*)$", line)
        if match:
            key_indent = len(match.group(1))
            body = [match.group(2)]
            for follower in step[index + 1:]:
                if follower.strip() and indent_of(follower) <= key_indent:
                    break
                body.append(follower.strip())
            return "\n".join(body).strip("|> \n")
    return None


def step_value(step, key):
    for line in step:
        match = re.match(rf"^\s+(?:- )?{re.escape(key)}:\s*(.*?)\s*$", line)
        if match:
            return match.group(1)
    return None


def run_steps(text):
    return [step for step in split_steps(text) if run_text(step) is not None]


def check_trigger(text):
    block = top_level_block(text, "on")
    if block is None:
        return ["no `on:` block"]
    triggers = [line.strip() for line in block if indent_of(line) == 2]
    if triggers != ["pull_request_target:"]:
        return [f"triggers must be only pull_request_target, found {triggers}"]
    types = [line.strip()[2:] for line in block if line.strip().startswith("- ")]
    if types != TRIGGER_TYPES:
        return [f"trigger types must be {TRIGGER_TYPES}, found {types}"]
    return []


def check_job_condition(text):
    conditions = [line for line in code_lines(text) if re.match(r"^    if:", line)]
    wanted = (
        "    if: ${{ github.event.pull_request.base.ref == "
        "github.event.repository.default_branch }}"
    )
    if [line.rstrip() for line in conditions] != [wanted]:
        return [f"the job needs exactly one `if:` comparing base ref and default branch: {conditions}"]
    return []


def check_permissions(text):
    problems = []
    block = top_level_block(text, "permissions")
    if block is None:
        return ["no top-level `permissions:` block"]
    if sorted(line.strip() for line in block) != sorted(PERMISSIONS):
        problems.append(f"permissions must be exactly {PERMISSIONS}, found {block}")
    if len([line for line in code_lines(text) if line.strip() == "permissions:"]) != 1:
        problems.append("there must be exactly one `permissions:` block")
    return problems


def check_no_secrets(text):
    return ["mentions `secrets.`"] if "secrets." in text else []


def check_no_expression_in_run(text):
    return [
        f"`${{{{` inside run: {run_text(step)!r}"
        for step in run_steps(text)
        if "${{" in run_text(step)
    ]


def allowed_place(expression, line):
    """Whether a `${{ }}` expression may appear on this (non-comment) line."""
    stripped = line.strip()
    if expression == "github.event.pull_request.number":
        return stripped.startswith(("PR_NUMBER: ", "group: "))
    if expression in (
        "github.event.pull_request.base.ref == github.event.repository.default_branch",
    ):
        return indent_of(line) == 4 and stripped.startswith("if: ")
    if expression == "github.sha":
        return stripped == "ref: ${{ github.sha }}"
    if expression == "github.token":
        return stripped == "GH_TOKEN: ${{ github.token }}"
    return False


def check_expression_places(text):
    problems = []
    for line in code_lines(text):
        for match in EXPRESSION.finditer(line):
            expression = match.group(1).strip()
            if not allowed_place(expression, line):
                problems.append(f"`${{{{ {expression} }}}}` is not allowed on: {line.strip()}")
    return problems


def check_checkout(text):
    uses = [
        (step, step_value(step, "uses"))
        for step in split_steps(text)
        if step_value(step, "uses") is not None
    ]
    checkouts = [(step, value) for step, value in uses if value.startswith("actions/checkout")]
    if len(checkouts) != 1:
        return [f"exactly one actions/checkout step is needed, found {len(checkouts)}"]
    step, value = checkouts[0]
    reference = value.split(" #")[0].strip()
    problems = []
    if not CHECKOUT_PIN.match(reference):
        problems.append(f"actions/checkout must be pinned to a 40-character SHA: {reference}")
    if step_value(step, "ref") != "${{ github.sha }}":
        problems.append("checkout must use `ref: ${{ github.sha }}`")
    if step_value(step, "persist-credentials") != "false":
        problems.append("checkout must set `persist-credentials: false`")
    return problems


def check_no_cache_or_artifact_action(text):
    problems = []
    for step in split_steps(text):
        value = step_value(step, "uses")
        if value is None:
            continue
        if not value.startswith("actions/checkout@") or any(
            word in value for word in FORBIDDEN_ACTIONS
        ):
            problems.append(f"only actions/checkout may be used, found: {value}")
    return problems


def check_run_steps(text):
    steps = run_steps(text)
    if len(steps) != 2:
        return [f"exactly two run: steps are needed, found {len(steps)}"]
    main, cleanup = steps
    problems = []
    if step_value(main, "if") is not None:
        problems.append("the main step must run unconditionally")
    if step_value(cleanup, "if") != CLEANUP_CONDITION:
        problems.append(f"the cleanup step needs `if: {CLEANUP_CONDITION}`")
    if MAIN_COMMAND not in run_text(main).splitlines():
        problems.append(f"the main step must run `{MAIN_COMMAND}`")
    if run_text(cleanup) != CLEANUP_COMMAND:
        problems.append(f"the cleanup step must run only `{CLEANUP_COMMAND}`")
    for name, step in (("main", main), ("cleanup", cleanup)):
        if not any(re.match(r"^\s+PR_NUMBER: \$\{\{ github.event.pull_request.number \}\}$", line)
                   for line in step):
            problems.append(f"the {name} step must get PR_NUMBER from the event in env")
        if not any(line.strip() == "GH_TOKEN: ${{ github.token }}" for line in step):
            problems.append(f"the {name} step must get GH_TOKEN from github.token in env")
    return problems


def check_timeouts(text):
    problems = []
    job_timeouts = [line.strip() for line in code_lines(text) if re.match(r"^    timeout-minutes:", line)]
    if job_timeouts != ["timeout-minutes: 6"]:
        problems.append(f"the job needs `timeout-minutes: 6`, found {job_timeouts}")
    steps = run_steps(text)
    if len(steps) == 2:
        for name, step, minutes in (("main", steps[0], "4"), ("cleanup", steps[1], "1")):
            if step_value(step, "timeout-minutes") != minutes:
                problems.append(f"the {name} step needs `timeout-minutes: {minutes}`")
    return problems


def check_concurrency(text):
    lines = text.splitlines()
    starts = [i for i, line in enumerate(lines) if line.strip() == "concurrency:"]
    if len(starts) != 1:
        return ["exactly one `concurrency:` block is needed"]
    block = []
    for line in lines[starts[0] + 1:]:
        if line.strip() and indent_of(line) <= indent_of(lines[starts[0]]):
            break
        block.append(line.strip())
    problems = []
    groups = [line for line in block if line.startswith("group:")]
    if len(groups) != 1 or "${{ github.event.pull_request.number }}" not in groups[0]:
        problems.append("the concurrency group must include the pull request number")
    if "cancel-in-progress: true" not in block:
        problems.append("concurrency needs `cancel-in-progress: true`")
    if not any(line.startswith("#") and "load-bearing" in line.lower() for line in block):
        problems.append("the concurrency block needs a comment saying it is load-bearing")
    return problems


def check_forbidden_text(text):
    return [f"mentions `{word}`" for word in FORBIDDEN_TEXT if word in text]


def check_scripts_are_level_files(text):
    scripts = {
        path for step in run_steps(text) for path in SCRIPT_PATH.findall(run_text(step))
    }
    if not scripts:
        return ["no script run from scripts/"]
    return [
        f"{path} is run by the workflow but is not in LEVEL_FILES"
        for path in sorted(scripts)
        if path not in pr_blast_radius.LEVEL_FILES
    ]


GUARDS = {
    "trigger": check_trigger,
    "job_condition": check_job_condition,
    "permissions": check_permissions,
    "no_secrets": check_no_secrets,
    "no_expression_in_run": check_no_expression_in_run,
    "expression_places": check_expression_places,
    "checkout": check_checkout,
    "no_cache_or_artifact_action": check_no_cache_or_artifact_action,
    "run_steps": check_run_steps,
    "timeouts": check_timeouts,
    "concurrency": check_concurrency,
    "forbidden_text": check_forbidden_text,
    "scripts_are_level_files": check_scripts_are_level_files,
}


def replace_once(old, new):
    def mutate(text):
        if old not in text:
            raise AssertionError(f"the workflow no longer contains {old!r}")
        return text.replace(old, new, 1)

    return mutate


# (guard that must report it, description, function that breaks a copy of the workflow)
BREAKS = [
    ("trigger", "pull_request instead of pull_request_target",
     replace_once("pull_request_target:", "pull_request:")),
    ("trigger", "an extra trigger type", replace_once("      - synchronize\n", "      - synchronize\n      - edited\n")),
    ("trigger", "a missing trigger type", replace_once("      - reopened\n", "")),
    ("trigger", "a second trigger", replace_once("\npermissions:", "\n  workflow_dispatch:\n\npermissions:")),
    ("job_condition", "no job condition",
     replace_once("    if: ${{ github.event.pull_request.base.ref == github.event.repository.default_branch }}\n", "")),
    ("job_condition", "a condition against a fixed branch",
     replace_once("github.event.repository.default_branch", "'main'")),
    ("permissions", "write access to contents", replace_once("contents: read", "contents: write")),
    ("permissions", "a missing permission", replace_once("  issues: read\n", "")),
    ("permissions", "an extra permission", replace_once("  issues: read\n", "  issues: read\n  actions: read\n")),
    ("no_secrets", "a secret", replace_once("${{ github.token }}", "${{ secrets.GITHUB_TOKEN }}")),
    ("no_expression_in_run", "an expression in run",
     replace_once('"$PR_NUMBER" --apply', '"${{ github.event.pull_request.number }}" --apply')),
    ("expression_places", "an expression in run",
     replace_once('"$PR_NUMBER" --apply', '"${{ github.event.pull_request.number }}" --apply')),
    ("expression_places", "a pull request title expression",
     replace_once("        PR_NUMBER: ${{ github.event.pull_request.number }}",
                  "        PR_NUMBER: ${{ github.event.pull_request.title }}")),
    ("expression_places", "the token in a with: block",
     replace_once("          persist-credentials: false", "          persist-credentials: false\n          token: ${{ github.token }}")),
    ("checkout", "a checkout pinned to a tag",
     lambda text: re.sub(r"actions/checkout@[0-9a-f]{40}", "actions/checkout@v4", text, count=1)),
    ("checkout", "a checkout of another ref", replace_once("ref: ${{ github.sha }}", "ref: main")),
    ("checkout", "persisted credentials", replace_once("persist-credentials: false", "persist-credentials: true")),
    ("checkout", "a second checkout",
     lambda text: text.replace("    steps:\n", "    steps:\n      - uses: actions/checkout@" + "0" * 40 + "\n", 1)),
    ("no_cache_or_artifact_action", "an artifact action",
     lambda text: text.replace("    steps:\n", "    steps:\n      - uses: actions/upload-artifact@" + "0" * 40 + "\n", 1)),
    ("no_cache_or_artifact_action", "a cache action",
     lambda text: text.replace("    steps:\n", "    steps:\n      - uses: actions/cache@" + "0" * 40 + "\n", 1)),
    ("run_steps", "a third run step", lambda text: text + "      - run: echo extra\n"),
    ("run_steps", "no cleanup condition", replace_once("if: failure() || cancelled()", "if: failure()")),
    ("run_steps", "no isolated mode in the main step",
     replace_once("python3 -I --check-hash-based-pycs always scripts/pr_blast_radius.py \"$PR_NUMBER\" --apply",
                  "python3 --check-hash-based-pycs always scripts/pr_blast_radius.py \"$PR_NUMBER\" --apply")),
    ("run_steps", "no isolated mode in the cleanup step",
     replace_once("run: python3 -I --check",
                  "run: python3 --check")),
    ("run_steps", "no hash-based pyc check in the main step",
     replace_once("python3 -I --check-hash-based-pycs always scripts/pr_blast_radius.py \"$PR_NUMBER\" --apply",
                  "python3 -I scripts/pr_blast_radius.py \"$PR_NUMBER\" --apply")),
    ("run_steps", "no hash-based pyc check in the cleanup step",
     replace_once("run: python3 -I --check-hash-based-pycs always scripts",
                  "run: python3 -I scripts")),
    ("run_steps", "no env token in the main step",
     replace_once("        GH_TOKEN: ${{ github.token }}\n", "", )),
    ("timeouts", "no job timeout", replace_once("    timeout-minutes: 6\n", "")),
    ("timeouts", "a longer main step timeout", replace_once("timeout-minutes: 4", "timeout-minutes: 5")),
    ("timeouts", "a longer cleanup timeout", replace_once("timeout-minutes: 1", "timeout-minutes: 2")),
    ("concurrency", "no cancel-in-progress", replace_once("cancel-in-progress: true", "cancel-in-progress: false")),
    ("concurrency", "one group for every pull request",
     lambda text: re.sub(r"(group: .*?)\$\{\{[^}]*\}\}", r"\1fixed", text, count=1)),
    ("concurrency", "no load-bearing comment", replace_once("Load-bearing", "Important")),
    ("forbidden_text", "head.sha", lambda text: text + "# head.sha\n"),
    ("forbidden_text", "head.ref", lambda text: text + "# head.ref\n"),
    ("forbidden_text", "refs/pull/", lambda text: text + "# refs/pull/1/head\n"),
    ("forbidden_text", "merge_commit_sha", lambda text: text + "# merge_commit_sha\n"),
    ("scripts_are_level_files", "a script outside LEVEL_FILES",
     replace_once('always scripts/pr_blast_radius.py "$PR_NUMBER" --not-rated',
                  'always scripts/not_a_level_file.py "$PR_NUMBER" --not-rated')),
]


class WorkflowGuardsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = WORKFLOW.read_text(encoding="utf-8")

    def test_workflow_passes_every_guard(self):
        for name, guard in GUARDS.items():
            with self.subTest(guard=name):
                self.assertEqual(guard(self.text), [])

    def test_every_guard_has_a_break_that_it_reports(self):
        self.assertEqual({name for name, _, _ in BREAKS}, set(GUARDS))

    def test_each_break_changes_the_workflow_and_is_reported_by_its_guard(self):
        for name, description, mutate in BREAKS:
            with self.subTest(guard=name, broken=description):
                broken = mutate(self.text)
                self.assertNotEqual(broken, self.text)
                self.assertNotEqual(GUARDS[name](broken), [])

    def test_workflow_has_no_tabs_or_windows_line_endings(self):
        self.assertNotIn("\t", self.text)
        self.assertNotIn("\r", self.text)


DOCS = ROOT / "docs/ci-and-conventions.md"
EXAMPLE = ROOT / "project-context.example.toml"

# What an adopter must be able to read in the docs: the files, one phrase per reason sentence's
# rule (contracts/comment-format.md), the settings the report reads and its fixed statements.
DOC_FILES = (".github/workflows/pr-blast-radius.yml", "scripts/pr_blast_radius.py")
DOC_RULES = (
    "the API budget is low",
    "did not list every changed file",
    "risk configuration",
    "files that set the level",
    "in reach of",
    "in the <route> route",
    "is in no route",
    "changes no files",
)
DOC_SETTINGS = (
    "[blast_radius]", "[blast_radius.routes]", "irreversible_failures", "paths", "profile",
    "agent-definitions/agents.toml",
)
DOC_STATEMENTS = (
    "Overlaps: none", "Compared:", "Overlaps not checked", "advice", "never proof",
    "required check", "Allow GitHub Actions to create and approve pull requests",
    "fork", "default branch",
    "profile that `agent-definitions/agents.toml` does not define",
    "stand in for them",
    "never says `Overlaps: none`",
)


class AdopterDocsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        text = DOCS.read_text(encoding="utf-8")
        start = text.index("\n## PR blast radius report")
        end = text.find("\n## ", start + 1)
        cls.docs = " ".join(text[start:end if end != -1 else None].split())

    def test_docs_name_the_files_rules_settings_and_statements(self):
        for group in (DOC_FILES, DOC_RULES, DOC_SETTINGS, DOC_STATEMENTS):
            for phrase in group:
                with self.subTest(phrase=phrase):
                    self.assertIn(phrase, self.docs)

    def test_each_doc_rule_phrase_is_in_the_reason_the_script_gives(self):
        changed = pr_blast_radius.ChangedFile
        config = blast_radius.BlastConfig(
            {"docs": "default"}, [blast_radius.Failure("loss", "x", ["db/**"])],
            {"docs": ["docs/**"]})
        reasons = {
            "the API budget is low": pr_blast_radius.rate([], True, config, budget_low=True),
            "did not list every changed file": pr_blast_radius.rate([], False, config),
            "risk configuration": pr_blast_radius.rate([], True, config, config_error=True),
            "files that set the level": pr_blast_radius.rate(
                [changed("project-context.toml", None, ())], True, config),
            "in reach of": pr_blast_radius.rate([changed("db/a.sql", None, ())], True, config),
            "in the <route> route": pr_blast_radius.rate(
                [changed("docs/a.md", None, ())], True, config),
            "is in no route": pr_blast_radius.rate([changed("x/a.md", None, ())], True, config),
            "changes no files": pr_blast_radius.rate([], True, config),
        }
        self.assertEqual(set(reasons), set(DOC_RULES))
        for phrase, rating in reasons.items():
            with self.subTest(phrase=phrase):
                self.assertIn(phrase.replace("<route>", "docs"), rating.reason)

    def test_example_has_a_route_with_paths_that_project_context_accepts(self):
        section = tomllib.loads(EXAMPLE.read_text(encoding="utf-8"))["blast_radius"]
        tables = [route for route in section["routes"].values() if isinstance(route, dict)]
        self.assertTrue(any(route.get("paths") for route in tables))
        project_context.validate_blast_radius(section)

    def test_example_comment_says_how_the_pull_request_report_uses_routes(self):
        text = " ".join(EXAMPLE.read_text(encoding="utf-8").replace("# ", "").split())
        self.assertIn("matches files only by a route's `paths`", text)
        self.assertIn("a file in no route is rated normal", text)


if __name__ == "__main__":
    unittest.main()
