"""Rule map test (every rule has a row, every row a rule, every enforcer exists).

`docs/rule-map.md` maps every rule of the toolkit part of `AGENTS.md`, and of every toolkit skill the
map lists, to what enforces it. This test fails when a top-level bullet has no bold lead, a lead has
no row, a row names a rule that no longer exists at its Where, an enforcer does not exist, an enforcer
is missing from a `check` or `partly` row, or a `partly` or `judgment` row has no note.
"""

import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_agents_md_budget import toolkit_part  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
MAP = ROOT / "docs" / "rule-map.md"
KINDS = ("check", "partly", "judgment")
HEADER = ["Rule", "Where", "Kind", "Enforcer", "Notes"]
SKILL_PATH = re.compile(r"^\.agents/skills/([a-z0-9-]+)/SKILL\.md$")
FENCE = re.compile(r"^ {0,3}(```|~~~)")
COMMENT = re.compile(r"<!--.*?-->", re.S)
LEAD = re.compile(r"^- \*\*(.+?)\*\*")


def parse_map(text):
    """The rows of the map's table as dicts; raises AssertionError on a malformed table."""
    lines = [line for line in text.splitlines() if line.startswith("|")]
    if len(lines) < 2:
        raise AssertionError("the rule map has no table")
    cells = [c.strip() for c in lines[0].strip().strip("|").split("|")]
    if cells != HEADER:
        raise AssertionError(f"the rule map header must be {HEADER}, not {cells}")
    rows = []
    for line in lines[2:]:
        parts = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(parts) != len(HEADER):
            raise AssertionError(f"a rule map row does not have {len(HEADER)} cells: {line}")
        rows.append(dict(zip(HEADER, parts)))
    return rows


def top_level_bullets(text):
    """Each column-0 `- ` line outside code fences and HTML comments: (lead or None, line)."""
    found, fence = [], None
    for line in COMMENT.sub("", text).splitlines():
        match = FENCE.match(line)
        if match:
            fence = None if fence == match.group(1) else (fence or match.group(1))
        elif not fence and line.startswith("- "):
            lead = LEAD.match(line)
            found.append((lead.group(1) if lead else None, line))
    return found


def squash(text):
    return " ".join(text.replace("**", "").split())


def enforcer_errors(enforcer, root):
    """Problems with one enforcer written as in the rule map; [] when it exists."""
    kind, _, rest = enforcer.partition(":")
    rest = rest.strip()
    if enforcer.startswith("scripts/"):
        name, _, subcommand = enforcer.partition(" ")
        path = root / name
        if not path.is_file():
            return [f"enforcer script does not exist: {name}"]
        if subcommand and subcommand not in path.read_text(encoding="utf-8"):
            return [f"enforcer subcommand {subcommand!r} is not in {name}"]
        return []
    if kind == "CI":
        for workflow in sorted((root / ".github" / "workflows").glob("*.yml")):
            names = re.findall(r"^\s+name:\s*['\"]?(.+?)['\"]?\s*$",
                               workflow.read_text(encoding="utf-8"), re.M)
            if rest in names:
                return []
        return [f"no workflow job is named {rest!r}"]
    if kind == "lefthook":
        hook, _, command = rest.partition("/")
        text = (root / "lefthook.yml").read_text(encoding="utf-8")
        block = re.search(rf"^{re.escape(hook)}:\n(.*?)(?=^\S|\Z)", text, re.M | re.S)
        if not block or not re.search(rf"^\s+{re.escape(command)}:", block.group(1), re.M):
            return [f"lefthook.yml has no {hook}/{command}"]
        return []
    if kind == "ruleset":
        text = (root / "scripts" / "bootstrap_github.py").read_text(encoding="utf-8")
        if f'"{rest}"' not in text:
            return [f"bootstrap_github.py does not write the ruleset rule {rest!r}"]
        return []
    return [f"unknown enforcer format: {enforcer!r}"]


def rule_exists(row, sources):
    """True when the row's rule is written at its Where. `sources`: path -> text."""
    text = sources.get(row["Where"])
    if text is None:
        return False
    if row["Where"] == "AGENTS.md" or SKILL_PATH.match(row["Where"]):
        if row["Where"] == "AGENTS.md":
            text = toolkit_part(text) or ""
        return row["Rule"] in {lead for lead, _line in top_level_bullets(text)}
    return squash(row["Rule"]).lower() in squash(text).lower()  # a doc states it as prose


def map_errors(rows, agents_text, skills, sources, root):
    """`agents_text`: the full AGENTS.md; `skills`: path -> text of the skills the map lists;
    `sources`: path -> text of every file the rows name."""
    errors = []
    toolkit = toolkit_part(agents_text)
    if toolkit is None:
        return ["AGENTS.md has no `## Toolkit rules` section"]
    leads = {("AGENTS.md", lead): line for lead, line in top_level_bullets(toolkit) if lead}
    for path, text in [("AGENTS.md", toolkit), *skills.items()]:
        for lead, line in top_level_bullets(text):
            if lead is None:
                errors.append(f"{path} has a top-level bullet without a bold lead: {line[:60]}")
            else:
                leads[(path, lead)] = line
    seen = set()
    for row in rows:
        key = (row["Where"], row["Rule"])
        if key in seen:
            errors.append(f"duplicate row: {row['Rule']} ({row['Where']})")
        seen.add(key)
        if row["Kind"] not in KINDS:
            errors.append(f"unknown Kind {row['Kind']!r} for {row['Rule']}")
        if not rule_exists(row, sources):
            errors.append(f"the rule no longer exists at its Where: {row['Rule']} ({row['Where']})")
        enforcers = [e.strip() for e in row["Enforcer"].split(";") if e.strip()]
        if row["Kind"] == "judgment" and enforcers:
            errors.append(f"a judgment row has an enforcer: {row['Rule']}")
        if row["Kind"] in ("check", "partly") and not enforcers:
            errors.append(f"a {row['Kind']} row has no enforcer: {row['Rule']}")
        for enforcer in enforcers:
            errors += [f"{e} ({row['Rule']})" for e in enforcer_errors(enforcer, root)]
        if row["Kind"] in ("partly", "judgment") and not row["Notes"]:
            errors.append(f"a {row['Kind']} row has no note: {row['Rule']}")
    for (path, lead), _line in sorted(leads.items()):
        if (path, lead) not in seen:
            errors.append(f"no row for the rule {lead!r} in {path}")
    return errors


# Hard rules that must stay as bullets of the toolkit part of AGENTS.md; deleting one fails here.
REQUIRED_LEADS = (
    "Ask the user before every commit and push.",
    "Run Spec Kit steps only through the `speckit-*` skills, and run their hooks.",
    "Follow the step order: specify, clarify, plan, tasks, analyze, implement.",
    "Spec and plan merge before tasks.",
    "Check roadmap dependencies before implementing or resuming.",
    "Relay every review finding to the user.",
    "Keep findings that bear on security out of issues and pull requests.",
)


def load_real():
    rows = parse_map(MAP.read_text(encoding="utf-8"))
    agents_text = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
    sources = {}
    for row in rows:
        path = ROOT / row["Where"]
        if path.is_file():
            sources[row["Where"]] = path.read_text(encoding="utf-8")
    skills = {w: t for w, t in sources.items() if SKILL_PATH.match(w)}
    sources["AGENTS.md"] = agents_text
    return rows, agents_text, skills, sources


class RealRuleMapTest(unittest.TestCase):
    def test_the_rule_map_matches_the_rules(self):
        rows, agents_text, skills, sources = load_real()
        self.assertEqual([], map_errors(rows, agents_text, skills, sources, ROOT))

    def test_the_hard_rules_are_still_bullets(self):
        leads = {lead for lead, _ in top_level_bullets(toolkit_part(load_real()[1]))}
        for lead in REQUIRED_LEADS:
            self.assertIn(lead, leads)

    def test_the_map_covers_the_two_procedure_skills(self):
        rows, _, skills, _ = load_real()
        for name in ("start-work", "open-pull-request"):
            self.assertIn(f".agents/skills/{name}/SKILL.md", skills)

    def test_the_new_checks_are_mapped(self):
        enforcers = " ; ".join(r["Enforcer"] for r in load_real()[0])
        for name in ("CI: YAML and JSON format", "lefthook: pre-commit/prettier",
                     "scripts/pr_conventions.py check-rule-change"):
            self.assertIn(name, enforcers)


AGENTS_FIXTURE = (
    "# Agent Instructions\n\n## Project rules\n\n- adopter bullet without a lead\n\n"
    "## Toolkit rules\n\nIntro.\n\n- **Ask first.** Always.\n- **Run the checks.** Always.\n"
)
SKILL_FIXTURE = "---\nname: x\n---\n\n# X\n\n- **Pull main.** Yes.\n"
SKILL = ".agents/skills/x/SKILL.md"
ROWS = [
    {"Rule": "Ask first.", "Where": "AGENTS.md", "Kind": "judgment", "Enforcer": "",
     "Notes": "no script can know"},
    {"Rule": "Run the checks.", "Where": "AGENTS.md", "Kind": "check",
     "Enforcer": "scripts/real.py check", "Notes": ""},
    {"Rule": "Pull main.", "Where": SKILL, "Kind": "partly", "Enforcer": "CI: Real job",
     "Notes": "the job checks the branch"},
]


class FixtureMapTest(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)
        (self.root / "scripts").mkdir()
        (self.root / "scripts" / "real.py").write_text("# check subcommand\n", encoding="utf-8")
        (self.root / ".github" / "workflows").mkdir(parents=True)
        (self.root / ".github" / "workflows" / "ci.yml").write_text(
            "jobs:\n  a:\n    name: Real job\n", encoding="utf-8")
        (self.root / "lefthook.yml").write_text(
            "pre-commit:\n  commands:\n    prettier:\n      run: x\npre-push:\n  scripts:\n    b.sh:\n      runner: sh\n",
            encoding="utf-8")
        (self.root / "scripts" / "bootstrap_github.py").write_text(
            'RULES = {"type": "pull_request"}\n', encoding="utf-8")

    def errors(self, rows=None, agents=AGENTS_FIXTURE, skill=SKILL_FIXTURE):
        rows = ROWS if rows is None else rows
        sources = {"AGENTS.md": agents, SKILL: skill}
        return map_errors(rows, agents, {SKILL: skill}, sources, self.root)

    def with_row(self, index, **changes):
        rows = [dict(r) for r in ROWS]
        rows[index].update(changes)
        return rows

    def test_a_consistent_map_passes(self):
        self.assertEqual([], self.errors())

    def test_the_adopters_section_is_never_read(self):
        # its bullet has no bold lead and no row, and that is fine
        self.assertEqual([], self.errors())

    def test_a_bullet_without_a_bold_lead_fails(self):
        agents = AGENTS_FIXTURE + "- plain bullet\n"
        self.assertTrue(any("without a bold lead" in e for e in self.errors(agents=agents)))

    def test_a_skill_bullet_without_a_bold_lead_fails(self):
        skill = SKILL_FIXTURE + "- plain bullet\n"
        self.assertTrue(any("without a bold lead" in e for e in self.errors(skill=skill)))

    def test_nested_bullets_and_code_fences_are_not_top_level(self):
        agents = AGENTS_FIXTURE + "  - nested one\n\n```\n- in a fence\n```\n"
        self.assertEqual([], self.errors(agents=agents))

    def test_a_lead_without_a_row_fails(self):
        agents = AGENTS_FIXTURE + "- **Brand new rule.** Text.\n"
        self.assertTrue(any("no row for the rule 'Brand new rule.'" in e
                            for e in self.errors(agents=agents)))

    def test_a_skill_lead_without_a_row_fails(self):
        skill = SKILL_FIXTURE + "- **Another.** Text.\n"
        self.assertTrue(any("no row for the rule 'Another.'" in e for e in self.errors(skill=skill)))

    def test_a_row_for_a_removed_rule_fails(self):
        agents = AGENTS_FIXTURE.replace("- **Ask first.** Always.\n", "")
        self.assertTrue(any("no longer exists" in e for e in self.errors(agents=agents)))

    def test_a_lead_folded_into_another_bullet_fails(self):
        # "- **Run the checks.**" is no longer its own bullet, so its row has no rule behind it
        agents = AGENTS_FIXTURE.replace(
            "- **Ask first.** Always.\n- **Run the checks.** Always.\n",
            "- **Ask first.** Always.- **Run the checks.** Always.\n")
        self.assertTrue(any("no longer exists" in e and "Run the checks" in e
                            for e in self.errors(agents=agents)))

    def test_a_row_for_a_missing_file_fails(self):
        rows = self.with_row(0, Where="docs/gone.md")
        self.assertTrue(any("no longer exists" in e for e in self.errors(rows=rows)))

    def test_a_missing_script_fails(self):
        rows = self.with_row(1, Enforcer="scripts/nope.py")
        self.assertTrue(any("does not exist" in e for e in self.errors(rows=rows)))

    def test_a_missing_subcommand_fails(self):
        rows = self.with_row(1, Enforcer="scripts/real.py absent-subcommand")
        self.assertTrue(any("subcommand" in e for e in self.errors(rows=rows)))

    def test_a_missing_ci_job_fails(self):
        rows = self.with_row(2, Enforcer="CI: Other job")
        self.assertTrue(any("no workflow job" in e for e in self.errors(rows=rows)))

    def test_lefthook_and_ruleset_enforcers_are_found_or_fail(self):
        for enforcer, ok in (("lefthook: pre-commit/prettier", True),
                             ("lefthook: pre-push/b.sh", True),
                             ("lefthook: pre-commit/missing", False),
                             ("ruleset: pull_request", True),
                             ("ruleset: deletion", False)):
            with self.subTest(enforcer=enforcer):
                rows = self.with_row(1, Enforcer=enforcer)
                self.assertEqual(ok, self.errors(rows=rows) == [])

    def test_an_unknown_enforcer_format_fails(self):
        rows = self.with_row(1, Enforcer="somewhere else")
        self.assertTrue(any("unknown enforcer" in e for e in self.errors(rows=rows)))

    def test_a_check_row_without_an_enforcer_fails(self):
        rows = self.with_row(1, Enforcer="")
        self.assertTrue(any("has no enforcer" in e for e in self.errors(rows=rows)))

    def test_a_judgment_row_with_an_enforcer_fails(self):
        rows = self.with_row(0, Enforcer="scripts/real.py")
        self.assertTrue(any("judgment row has an enforcer" in e for e in self.errors(rows=rows)))

    def test_partly_and_judgment_rows_need_a_note(self):
        for index in (0, 2):
            with self.subTest(index=index):
                rows = self.with_row(index, Notes="")
                self.assertTrue(any("has no note" in e for e in self.errors(rows=rows)))

    def test_an_unknown_kind_fails(self):
        rows = self.with_row(0, Kind="maybe")
        self.assertTrue(any("unknown Kind" in e for e in self.errors(rows=rows)))

    def test_a_duplicate_row_fails(self):
        self.assertTrue(any("duplicate" in e for e in self.errors(rows=ROWS + [ROWS[0]])))

    def test_a_doc_row_is_found_by_its_prose(self):
        rows = self.with_row(0, Where="docs/x.md", Rule="Bootstrap review exception")
        sources = {"AGENTS.md": AGENTS_FIXTURE, SKILL: SKILL_FIXTURE,
                   "docs/x.md": "## Bootstrap review exception\n\ntext\n"}
        errors = map_errors(rows, AGENTS_FIXTURE, {SKILL: SKILL_FIXTURE}, sources, self.root)
        self.assertFalse([e for e in errors if "no longer exists" in e])
        self.assertTrue([e for e in errors if "Ask first" in e])  # AGENTS.md lead lost its row

    def test_a_malformed_table_is_rejected(self):
        with self.assertRaises(AssertionError):
            parse_map("| Rule | Where |\n| --- | --- |\n| a | b |\n")
        with self.assertRaises(AssertionError):
            parse_map("| Rule | Where | Kind | Enforcer | Notes |\n| --- | --- | --- | --- | --- |\n| a | b |\n")
        with self.assertRaises(AssertionError):
            parse_map("no table here\n")


if __name__ == "__main__":
    unittest.main()
