"""Guard tests for the Blast radius rules in the `start-work` skill (003 FR-013, FR-014, FR-016, FR-019) and the
security wording around them, including the merge danger door call of the pull request template.

The skill is prose that agents follow, so the rules must not be dropped or reworded away:
- the filing rule: an agent filing a typed issue writes its Blast radius block with the
  `issue-block` command and `--apply`, choosing the route from the route table and the failures in
  reach from the project's list, not from the type prefix, and escalating to `critical-review`
  when unsure;
- the escalation rule: work with an irreversible failure in reach, or a shared-contract change,
  gets a plan and a review by an agent on the `critical-review` profile before its branch
  starts, with the review's result posted on the issue as a comment whose first line is
  `**Critical review:** approve` or `**Critical review:** request changes` (the line
  `start_work.py` reads; the test builds both from `start_work.APPROVAL`), saying only that the review ran, its verdict and the findings that do not
  bear on security;
- the recheck rule: `start_work.py` runs the collision recheck right after it creates the branch;
  no Git hook runs it;
- what the agent does on `issue-block` exit 1 and exit 2 (part of the filing rule);
- the repository-wide rule that findings that bear on security stay out of issues and pull requests
  until their fix is merged on `main` and go to the user, in `AGENTS.md`, the `start-work` skill, the `open-pull-request` skill, `docs/review-and-approvals.md`,
  the pull-request mode of `agent-definitions/code-reviewer.md`, the `code-review-and-quality` skill
  and `agent-definitions/security-auditor.md`;
- both reviewer agent definitions name the review lines `start_work.py` reads, built from `start_work.APPROVAL`.

Each phrase is guarded: `test_every_phrase_is_guarded` removes it and expects the check to fail.
"""

import json
import re
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))
import blast_radius  # noqa: E402
import start_work  # noqa: E402
from skill_text_helpers import check_links, doc_anchors, remove_phrase, section_of, squash  # noqa: E402
from test_roadmap_dependency_workflow import read_hook_entries  # noqa: E402

AGENTS = ROOT / "AGENTS.md"
START_WORK = ROOT / ".agents" / "skills" / "start-work" / "SKILL.md"
OPEN_PR = ROOT / ".agents" / "skills" / "open-pull-request" / "SKILL.md"
README_ANCHOR = "scripts/README.md#issue-block"
FILING_LEAD = "An agent filing a typed issue writes its Blast radius block with the command."
RECHECK_LEAD = "After creating a typed-issue branch, recheck for colliding open work."
RECHECK_ANCHOR = "scripts/README.md#recheck"
# The review lines the skill tells agents to write, built from the line `start_work.py` reads, so
# the prose and the code cannot drift apart.
APPROVE_LINE = start_work.APPROVAL
REQUEST_CHANGES_LINE = APPROVE_LINE.removesuffix("approve") + "request changes"
ESCALATION_LEAD = "Escalate work that can cause an irreversible failure or changes a shared contract."

# rule -> the phrases that make it up
RULES = {
    "filing": (
        FILING_LEAD,
        "python3 scripts/blast_radius.py issue-block",
        "--files <path>...",
        "--apply",
        "adding `--route <route>` when `project-context.toml` sets a route table",
        "Choose the route from that table",
        "`--in-reach <name>` for each irreversible failure in reach",
        "`--contract-change` for a shared-contract change",
        "the failures in reach from the project's list of irreversible failures",
        "not from the type prefix",
        "when unsure whether a failure is in reach, add it with `--in-reach`",
        "`--in-reach <name>` for a failure whose `paths` cover a file the work creates",
        "`--files` cannot cite a file that does not exist yet",
        "when unsure whether a shared contract changes, add `--contract-change`",
        "Add `--in-reach <name>` for a failure whose `paths` cover a file the work creates, because "
        "`--files` cannot cite a file that does not exist yet",
        "If the command exits 1 saying the issue was opened by someone outside the project, file a "
        "typed issue owned by the project that links to that issue, and write the block there; for "
        "any other exit 1, fix the command or the cause the message names",
        "If it exits 2 (the body changed, or reading the issue or the open items, or writing the "
        "issue, failed), run the command again once; if it fails again, show the error to the user",
        README_ANCHOR,
    ),
    "escalation": (
        ESCALATION_LEAD,
        "an irreversible failure in reach",
        "a shared-contract change",
        "gets a plan and a review",
        "a `## Plan` section in the issue body",
        "the approach, the files to change, how the change is verified, and how a mistake would be "
        "noticed or undone",
        "a review by an agent on the `critical-review` profile (`code-reviewer` or `security-auditor`)",
        "before its branch starts",
        "and the review's result is posted as a comment on the issue",
        f"whose first line is `{APPROVE_LINE}` or `{REQUEST_CHANGES_LINE}`",
        "says only that the review ran, its verdict and the findings that do not bear on security",
        "`start_work.py` refuses to create the branch until the issue has the `## Plan` section and "
        "the latest such comment from a project member is `approve`",
        "findings that bear on security go to the user; see the security rule in `AGENTS.md`)",
        "For a shared-contract change, first suggest a roadmap entry (see the \"Suggest a roadmap "
        "entry\" rule in `AGENTS.md`)",
        "if the user keeps the typed issue, it gets the `## Plan` section",
        "A security problem that is not public is handled as `AGENTS.md` says",
    ),
    "recheck": (
        RECHECK_LEAD,
        "`python3 scripts/start_work.py` runs `python3 scripts/blast_radius.py recheck --issue <number>`",
        "right after it creates the branch",
        RECHECK_ANCHOR,
        "shows the overlaps as warnings",
        "they never block the branch",
        "If the recheck could not run, the command says so and goes on",
        "No Git hook runs it",
    ),
}

EXCEPTION = (
    "A security finding the maintainer rejects despite the Merge Gates is recorded only as rejected"
)
SECURITY_LEAD = "Keep findings that bear on security out of issues and pull requests."
CITATION = "see the security rule in `AGENTS.md`"

# (name, file, pattern of the heading whose section holds the phrases, phrases)
SECURITY_GUARDS = (
    ("agents-md", "AGENTS.md", re.compile(r"^- \*\*Keep findings that bear on security.*$", re.M), (
        f"**{SECURITY_LEAD}**",
        "Findings from `code-reviewer` or `security-auditor` stay out of bodies, comments, review "
        "comments and the Open decisions comment until their fix is merged on `main`; they go to "
        "the user",
        "When unsure, treat it as one. On a public repository these are public",
        EXCEPTION,
        "A non-public security problem gets no public typed issue and no `## Plan` section: stop and "
        "ask the user",
    )),
    ("docs-delegated", "docs/review-and-approvals.md", r"^Delegated review fixes$", (
        "A finding that bears on security goes only to the user, and stays out of issues and pull "
        "requests until its fix is merged on `main`",
        "A security finding that the constitution's Merge Gates require fixed and the maintainer "
        "rejects is recorded in the pull request only as rejected, "
        "with the reason held by the maintainer (see the security rule in `AGENTS.md`)",
    )),
    ("docs-open-decisions", "docs/review-and-approvals.md", r"Open decisions", (
        "Findings that bear on security never go in the comment or the PR body, and stay out of "
        "every issue and pull request until their fix is merged on `main`",
    )),
    ("docs-bootstrap-except", "docs/review-and-approvals.md", r"^Bootstrap review exception$", (
        "No other finding is handed to the user to decide (a finding that bears on security goes to "
        "the user): dropped and FYI findings",
    )),
    ("bootstrap-guide-skill", ".agents/skills/bootstrap-guide/SKILL.md",
     r"^Reviewing the bootstrap pull request$", (
        "a finding that bears on security is never listed in the pull request body: it goes only "
        "to the user",
    )),
    ("start-work-skill", ".agents/skills/start-work/SKILL.md", r"^Work that is not a Spec Kit task$", (
        "findings that bear on security go to the user; see the security rule in `AGENTS.md`",
    )),
    ("code-reviewer-door", "agent-definitions/code-reviewer.md", r"^PR Mode$", (
        "A door call or reason that bears on security is held back like a security finding and "
        "goes only to the caller",
    )),
    ("review-skill-door", ".agents/skills/code-review-and-quality/SKILL.md",
     re.compile(r"^- \[ \] Door: one-way or two-way.*$", re.M), (
        "A door call that bears on security is held back like a security finding",
    )),
    ("open-pull-request-skill", ".agents/skills/open-pull-request/SKILL.md", r"^The pull request$", (
        "Keep security details out of every Merge danger line",
    )),
    ("docs-merge-danger", "docs/review-and-approvals.md", r"^Merge danger$", (
        "Security details stay out of every Merge danger line",
    )),
    ("code-reviewer-description", "agent-definitions/code-reviewer.md",
     re.compile(r"^description:.*$", re.M), (
        "(findings that bear on security go only to the caller)",
    )),
    ("sub-agents-table", "docs/sub-agents.md",
     re.compile(r"^\| \[`code-reviewer`\].*$", re.M), (
        "(findings that bear on security go only to the caller)",
    )),
    ("docs-bootstrap", "docs/review-and-approvals.md", r"^Bootstrap review exception$", (
        "A finding that bears on security is never listed in the review notes or the pull request "
        "body: it goes only to the user",
    )),
    ("bootstrap-review-skill", ".agents/skills/bootstrap-guide/references/bootstrap-review.md",
     r"^The bootstrap review$", (
        "A finding that bears on security is the exception: it goes only to the user, never into "
        "the notes file or the pull request body.",
    )),
    ("docs-bootstrap-notes", "docs/bootstrap.md", r"^One bootstrap pull request$", (
        "A finding that bears on security is never listed there: it goes only to you.",
    )),
    ("code-reviewer", "agent-definitions/code-reviewer.md", r"^PR Mode$", (
        "Hold back findings that bear on security: do not post them as line comments or in the "
        "review summary body",
        "report them only to the caller, in the closing summary, until their fix is merged on `main`",
        "Also list findings held back because they bear on security, in the same one-line format, "
        "marked as held back",
    )),
    ("review-skill", ".agents/skills/code-review-and-quality/SKILL.md",
     r"^Step 4: Categorize Findings$", (
        "**Findings that bear on security.**",
        "hold back findings that bear on security and report them only to the caller",
        "until their fix is merged on `main`",
    )),
    ("security-auditor", "agent-definitions/security-auditor.md", r"^Rules$", (
        "Report findings only to the caller. Never post a finding to an issue, a pull request or a "
        "comment",
        "until its fix is merged on `main`",
    )),
)

EXTENSIONS = ROOT / ".specify" / "extensions.yml"
PLAN_SKILL = ROOT / ".agents" / "skills" / "blast-radius-plan" / "SKILL.md"
PLAN_COMMAND = (
    "python3 scripts/blast_radius.py plan-section <feature dir> --route <route> --files ... --apply"
)
# the phrases that make up the plan-section skill (FR-009, research R9)
PLAN_SKILL_PHRASES = (
    "choose the route from the route table",
    "`[blast_radius]` section of `project-context.toml`",
    "which irreversible failures are in reach from the project's list",
    "`--in-reach <name>` for each one",
    "`--contract-change` when the work changes a shared contract",
    "When unsure, add `--in-reach` for it",
    "`--in-reach <name>` for a failure whose `paths` cover a file the work creates",
    "`--files` cannot cite a file that does not exist yet",
    "When unsure, add `--contract-change`.",
    "list only the existing tracked files the plan expects to change",
    "leave out files the plan creates",
    "the existing files the new ones are wired into",
    "Leave out `--route` when no route table is set",
    "`--in-reach` when no irreversible-failure list is set",
    "run the command once more",
    "show its error and stop",
    "Never edit the section by hand to get past it",
    "before the Phase branch starts",
    "`critical-review` profile (`code-reviewer` or `security-auditor`)",
    "go to the user, not into issues or pull requests",
    "Run this after `speckit-plan`",
    "Resolve the feature directory",
    PLAN_COMMAND,
)


def hook_errors(text=None):
    """Problems with the plan hook in `text` (the repository's hook file when none is given)."""
    text = EXTENSIONS.read_text(encoding="utf-8") if text is None else text
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "extensions.yml"
        path.write_text(text, encoding="utf-8")
        hooks = read_hook_entries(path).get("after_plan", [])
    found = [h for h in hooks if h.get("command") == "blast-radius.plan"]
    if len(found) != 1:
        return ["after_plan has no single blast-radius.plan hook"]
    return [f"blast-radius.plan lacks {k}: {v}" for k, v in (("enabled", "true"), ("optional", "false"))
            if found[0].get(k) != v]


def plan_skill_errors(text):
    errors = []
    if not re.match(r"---\nname: blast-radius-plan\ndescription: .+\n---\n", text):
        errors.append("the skill lacks front matter with name and description")
    flat = squash(text)
    errors += [f"the skill lacks {p!r}" for p in PLAN_SKILL_PHRASES if squash(p) not in flat]
    return errors


def bullets(text):
    """The top-level bullets of the start-work skill, each with its continuation lines."""
    return re.split(r"\n(?=- |#)", text)


def bullet(text, lead):
    """The bullet of the skill that starts with the bold lead sentence."""
    for item in bullets(text):
        if item.startswith(f"- **{lead}**"):
            return item
    return ""


def check_rules(text):
    errors = []
    for name, lead in (("filing", FILING_LEAD), ("escalation", ESCALATION_LEAD),
                       ("recheck", RECHECK_LEAD)):
        flat = squash(bullet(text, lead))
        if not flat:
            errors.append(f"the start-work skill has no {name} bullet that starts with {lead!r}")
            continue
        errors += [f"the {name} rule lacks {p!r}" for p in RULES[name] if squash(p) not in flat]
    return errors


def security_errors(name, text):
    for guard, path, pattern, phrases in SECURITY_GUARDS:
        if guard != name:
            continue
        if isinstance(pattern, re.Pattern):  # a compiled pattern anchors to one line
            found = pattern.search(text)
            body = found.group(0) if found else None
        else:  # a string anchors to the section under the matching heading
            body = section_of(text, pattern)
        if body is None:
            return [f"{path} has no section or line matching {pattern!r}"]
        flat = squash(body)
        return [f"{path} lacks {p!r}" for p in phrases if squash(p) not in flat]


class BlastRadiusRulesTest(unittest.TestCase):
    def setUp(self):
        self.text = START_WORK.read_text(encoding="utf-8")
        self.agents = AGENTS.read_text(encoding="utf-8")

    def test_the_review_lines_are_the_ones_start_work_reads(self):
        for line in (APPROVE_LINE, REQUEST_CHANGES_LINE):
            self.assertTrue(start_work.REVIEW_LINE.fullmatch(line), line)

    def test_the_reviewer_agents_name_the_review_lines(self):
        for path in ("agent-definitions/code-reviewer.md", "agent-definitions/security-auditor.md"):
            text = squash((ROOT / path).read_text(encoding="utf-8"))
            for line in (APPROVE_LINE, REQUEST_CHANGES_LINE):
                with self.subTest(path=path, line=line):
                    self.assertIn(f"`{line}`", text)

    def test_the_rules_are_in_the_start_work_skill(self):
        self.assertEqual([], check_rules(self.text))

    def test_the_rules_sit_next_to_the_typed_issue_rule(self):
        items = [i.split("**")[1] for i in bullets(self.text) if i.startswith("- **")]
        start = next(n for n, lead in enumerate(items) if lead.startswith("Do not invent"))
        self.assertEqual(FILING_LEAD, items[start + 1])
        self.assertEqual(ESCALATION_LEAD, items[start + 2])

    def test_the_recheck_rule_follows_the_escalation_rule(self):
        items = [i.split("**")[1] for i in bullets(self.text) if i.startswith("- **")]
        self.assertEqual(RECHECK_LEAD, items[items.index(ESCALATION_LEAD) + 1])

    def test_the_recheck_command_exists_as_the_rule_writes_it(self):
        args = blast_radius.build_parser().parse_args(["recheck", "--issue", "5"])
        self.assertEqual(("recheck", "5", None), (args.command, args.issue, args.feature))

    def test_the_recheck_anchor_exists(self):
        path, _, anchor = RECHECK_ANCHOR.partition("#")
        readme = (ROOT / path).read_text(encoding="utf-8")
        self.assertIn(anchor, doc_anchors(readme))

    def test_every_phrase_is_guarded(self):
        for name, phrases in RULES.items():
            for phrase in phrases:
                with self.subTest(rule=name, phrase=phrase):
                    broken = remove_phrase(self.text, phrase)
                    self.assertTrue(check_rules(broken), phrase)

    def test_the_security_rule_is_in_every_file(self):
        for name, path, _, _ in SECURITY_GUARDS:
            with self.subTest(name=name):
                text = (ROOT / path).read_text(encoding="utf-8")
                self.assertEqual([], security_errors(name, text))

    def test_every_security_phrase_is_guarded(self):
        for name, path, _, phrases in SECURITY_GUARDS:
            text = (ROOT / path).read_text(encoding="utf-8")
            for phrase in phrases:
                with self.subTest(file=name, phrase=phrase):
                    self.assertTrue(security_errors(name, remove_phrase(text, phrase)), phrase)

    def test_unfixed_security_findings_wording_is_gone(self):
        # the old wording ("unfixed security findings") is replaced by "findings that bear on security"
        files = {path for _, path, _, _ in SECURITY_GUARDS}
        files.add("agent-definitions/code-reviewer.md")
        for path in sorted(files):
            text = (ROOT / path).read_text(encoding="utf-8")
            with self.subTest(path=path):
                self.assertNotIn("unfixed security finding", squash(text).lower())

    def test_the_rule_the_security_wording_cites_exists(self):
        # the docs and the skills point at the security rule in AGENTS.md; it must be there
        self.assertIn(f"**{SECURITY_LEAD}**", self.agents)
        docs = (ROOT / "docs" / "review-and-approvals.md").read_text(encoding="utf-8")
        self.assertIn(CITATION, squash(docs))

    def test_the_escalation_rule_does_not_ask_for_a_full_plan(self):
        # chores may skip the full Spec Kit flow, so the rule asks for a plan, not a full one
        self.assertNotIn("full plan", bullet(self.text, ESCALATION_LEAD))

    def test_a_missing_rule_is_reported(self):
        for lead in (FILING_LEAD, ESCALATION_LEAD, RECHECK_LEAD):
            broken = remove_phrase(self.text, f"- **{lead}**")
            self.assertTrue(check_rules(broken), lead)

    def test_the_command_and_options_exist(self):
        self.assertTrue((ROOT / "scripts" / "blast_radius.py").is_file())
        parser = blast_radius.build_parser()
        # the parser accepts the command exactly as the rule writes it
        args = parser.parse_args(["issue-block", "1", "--route", "r", "--files", "a.py",
                                  "--in-reach", "x", "--contract-change", "--apply"])
        self.assertEqual("issue-block", args.command)
        self.assertTrue(args.apply)
        self.assertEqual(["x"], args.in_reach)
        self.assertTrue(args.contract_change)

    def test_the_anchor_the_rule_links_exists(self):
        path, _, anchor = README_ANCHOR.partition("#")
        readme = (ROOT / path).read_text(encoding="utf-8")
        self.assertIn(anchor, doc_anchors(readme))

    def test_the_rules_the_escalation_rule_cites_exist_in_agents_md(self):
        escalation = squash(bullet(self.text, ESCALATION_LEAD))
        for lead in (SECURITY_LEAD, "Suggest a roadmap entry for cross-cutting work."):
            self.assertIn(f"**{lead}**", self.agents)
        self.assertIn("the security rule in `AGENTS.md`", escalation)
        self.assertIn('the "Suggest a roadmap entry" rule in `AGENTS.md`', escalation)

    def test_the_named_profile_and_route_table_exist(self):
        agents = tomllib.loads((ROOT / "agent-definitions" / "agents.toml").read_text("utf-8"))
        self.assertIn("critical-review", agents["profiles"])
        for name in ("code-reviewer", "security-auditor"):
            self.assertEqual("critical-review", agents["agents"][name], name)
        example = tomllib.loads((ROOT / "project-context.example.toml").read_text("utf-8"))
        self.assertIn("routes", example["blast_radius"])
        self.assertIn("irreversible_failures", example["blast_radius"])


class PlanHookTest(unittest.TestCase):
    def test_the_hook_is_registered_and_mandatory(self):
        self.assertEqual([], hook_errors())

    def test_a_removed_or_changed_hook_is_reported(self):
        text = EXTENSIONS.read_text(encoding="utf-8")
        self.assertIn("command: blast-radius.plan", text)
        for old, new in (("command: blast-radius.plan", "command: other.plan"),
                         ("  after_plan:", "  after_planx:")):
            with self.subTest(old=old):
                self.assertIn(old, text)
                broken = text.replace(old, new)
                self.assertTrue(hook_errors(broken))

    def test_enabled_and_optional_are_checked(self):
        text = EXTENSIONS.read_text(encoding="utf-8")
        start = text.index("command: blast-radius.plan")
        for old, new in (("enabled: true", "enabled: false"), ("optional: false", "optional: true")):
            with self.subTest(old=old):
                head, tail = text[:start], text[start:]
                self.assertIn(old, tail)
                self.assertTrue(hook_errors(head + tail.replace(old, new, 1)))

    def test_the_hook_names_the_skill(self):
        # the skill folder is the hook's command with its dot turned into a dash, as for
        # `plan-merged.check` and `plan-merged-check`
        hooks = read_hook_entries(EXTENSIONS)["after_plan"]
        command = next(h["command"] for h in hooks if h["command"].startswith("blast-radius."))
        skill = ROOT / ".agents" / "skills" / command.replace(".", "-")
        self.assertEqual(PLAN_SKILL, skill / "SKILL.md")
        self.assertIn(f"name: {skill.name}", skill.joinpath("SKILL.md").read_text(encoding="utf-8"))


class PlanSkillTest(unittest.TestCase):
    def setUp(self):
        self.text = PLAN_SKILL.read_text(encoding="utf-8")

    def test_the_skill_says_what_the_agent_does(self):
        self.assertEqual([], plan_skill_errors(self.text))

    def test_every_phrase_is_guarded(self):
        for phrase in PLAN_SKILL_PHRASES:
            with self.subTest(phrase=phrase):
                self.assertTrue(plan_skill_errors(remove_phrase(self.text, phrase)), phrase)

    def test_missing_front_matter_is_reported(self):
        self.assertTrue(plan_skill_errors(self.text.split("---\n", 2)[2]))

    def test_the_command_and_options_exist(self):
        args = blast_radius.build_parser().parse_args(
            ["plan-section", "specs/001-x", "--route", "r", "--files", "a.py",
             "--in-reach", "x", "--contract-change", "--apply"])
        self.assertEqual("plan-section", args.command)
        self.assertTrue(args.apply and args.contract_change)
        self.assertEqual(["x"], args.in_reach)

    def test_the_names_the_skill_mentions_exist(self):
        self.assertEqual([], check_links(self.text, PLAN_SKILL))
        self.assertIn("scripts/blast_radius.py", self.text)
        self.assertTrue((ROOT / "scripts" / "blast_radius.py").is_file())
        self.assertIn("`project-context.toml`", self.text)
        self.assertTrue((ROOT / "project-context.example.toml").is_file())
        for path in re.findall(r"`((?:scripts|docs|specs|\.agents)/[^`\s]+?\.(?:py|md|toml))`", self.text):
            self.assertTrue((ROOT / path).is_file(), path)

    def test_no_integration_manifest_lists_the_hook_or_the_skill(self):
        # SC-006: Spec Kit's own files stay untouched
        for manifest in sorted((ROOT / ".specify" / "integrations").glob("*.manifest.json")):
            for path in json.loads(manifest.read_text(encoding="utf-8"))["files"]:
                text = (ROOT / path).read_text(encoding="utf-8", errors="replace")
                with self.subTest(manifest=manifest.name, path=path):
                    self.assertNotIn("blast-radius", text)
                    self.assertNotIn("blast_radius", text)


if __name__ == "__main__":
    unittest.main()
