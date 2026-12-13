import contextlib
import copy
import importlib.util
import io
import os
import re
import subprocess
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))

from fake_github import FakeGitHub, OWNER, REPO  # noqa: E402
# Importing project_board registers sync_task_issues in sys.modules, which the import below relies on.
import project_board  # noqa: E402
import check_roadmap  # noqa: E402
import check_roadmap_dependencies  # noqa: E402
import roadmap_issues  # noqa: E402
import sync_task_issues  # noqa: E402

SCRIPT_PATH = Path(__file__).with_name("sync-roadmap-issues.py")
SPEC = importlib.util.spec_from_file_location("sync_roadmap_issues", SCRIPT_PATH)
sync_roadmap_issues = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(sync_roadmap_issues)


ENTRY_008 = {"id": "008", "title": "Example"}
PATH_008 = "specs/008-example"


def legacy_body(variant, entry=ENTRY_008, path=PATH_008):
    """A spec-plan body as an earlier template rendered it (no hash marker).

    Variants, by the commit that introduced them: initial (3178743), approvals (e10b3e9),
    purpose (fb34ec5), manual-sync (457ad88).
    """
    roadmap_id, title = entry["id"], entry["title"]
    develop = (
        f"`gh issue develop <issue-number> --base main --name "
        f"<issue-number>-spec-{roadmap_id}-create-and-approve-spec-and-plan --checkout`"
    )
    pull = f"- [ ] Pull `main`, then create the branch from this issue with {develop}, where `<issue-number>` is this issue's number"
    marker = roadmap_issues.planning_marker(roadmap_id, "spec-plan")
    if variant in ("initial", "approvals"):
        approvals = (
            "(default 1; 0 only where the constitution allows a solo project; the constitution wins), and it is merged"
            if variant == "initial"
            else "(required, no implicit default; the constitution wins; 0 is valid only where the "
            "constitution allows a solo project), and it is merged"
        )
        return "\n".join(
            [
                marker,
                "",
                f"Planning issue for roadmap entry **{roadmap_id} — {title}**: create and approve the "
                "specification and plan. Use this issue for the spec-and-plan branch and pull request; "
                "merging that pull request closes it. Follow `AGENTS.md` for the full rules.",
                "",
                pull,
                "- [ ] Around each Spec Kit command below, run every `before_` and `after_` hook that "
                "`.specify/extensions.yml` defines for it (for example `before_specify`, and "
                "`speckit-clarify` as the `after_specify` hook)",
                f"- [ ] `speckit-specify` with `SPECIFY_FEATURE_DIRECTORY={path}` "
                f"(the directory prefix must be `{roadmap_id}`)",
                "- [ ] The user reviews and approves the spec",
                "- [ ] `speckit-plan` (research, data model, contracts, quickstart)",
                "- [ ] Keep the roadmap plan-only; GitHub records specification and implementation progress",
                "- [ ] `code-review-and-quality` review of the final diff (through `code-reviewer`)",
                "- [ ] The pull request has the independent approvals the constitution requires, mirrored in "
                f"`[review] required_approvals` in `project-context.toml` {approvals}",
                "",
                "Do not run `speckit-tasks` on this branch: the initial `tasks.md` is generated on the "
                "Phase 1 implementation branch after this pull request is merged.",
                "",
            ]
        )
    merge = (
        "then merge. Merging closes this issue and unblocks Phase 1."
        if variant == "purpose"
        else "then merge. Merging closes this issue; Phase 1 is unblocked by the next manual roadmap "
        "sync run with **Apply changes** selected."
    )
    return "\n".join(
        [
            marker,
            "",
            f"**Purpose:** write and get approval for the specification and plan of roadmap entry "
            f"**{roadmap_id} — {title}**. No implementation happens here; that starts later on the "
            "Phase 1 issue.",
            "",
            "**What to do, in order**, in your coding agent in this repository:",
            "",
            pull,
            f"- [ ] Run `speckit-specify` with `SPECIFY_FEATURE_DIRECTORY={path}` "
            f"(the directory prefix must be `{roadmap_id}`)",
            "- [ ] Run `speckit-clarify` and answer its questions",
            "- [ ] Ask the user to review and approve the spec before planning",
            "- [ ] Run `speckit-plan` (research, data model, contracts, quickstart)",
            "- [ ] Open the pull request with the spec and plan only, and run `code-review-and-quality` "
            "on the final diff (through `code-reviewer`)",
            "- [ ] Get the independent approvals the constitution requires, mirrored in "
            "`[review] required_approvals` in `project-context.toml` (required, no implicit "
            "default; the constitution wins; 0 is valid only where the constitution allows a solo "
            f"project), {merge}",
            "",
            "**Rules that apply along the way:**",
            "",
            "- Around each Spec Kit command, run every `before_` and `after_` hook that "
            "`.specify/extensions.yml` defines for it (for example `before_specify`; `speckit-clarify` "
            "is the `after_specify` hook)",
            "- Keep the roadmap plan-only; GitHub records specification and implementation progress",
            "- Do not run `speckit-tasks` on this branch: the initial `tasks.md` is generated on the "
            "Phase 1 implementation branch after this pull request is merged",
            "- `AGENTS.md` has the full rules",
            "",
        ]
    )


class SpecPlanBodyTest(unittest.TestCase):
    def test_approval_line_keeps_the_solo_project_caveat(self):
        body = roadmap_issues.spec_plan_body({"id": "008", "title": "Example"}, "specs/008-example")
        text = " ".join(body.split())
        self.assertIn("required, no implicit default; the constitution wins", text)
        self.assertIn("0 is valid only where the constitution allows a solo project", text)

    def test_body_states_purpose_then_steps_in_order(self):
        body = roadmap_issues.spec_plan_body({"id": "008", "title": "Example"}, "specs/008-example")
        self.assertIn("**Purpose:** write and get approval", body)
        steps = body.split("**What to do, in order**")[1].split("**Rules that apply")[0]
        self.assertLess(steps.index("gh issue develop"), steps.index("`speckit-specify`"))
        self.assertLess(steps.index("`speckit-specify`"), steps.index("`speckit-clarify`"))
        self.assertLess(steps.index("`speckit-clarify`"), steps.index("`speckit-plan`"))
        self.assertIn("Do not run `speckit-tasks` on this branch", body)

    def test_merge_line_names_the_sync_on_merge_and_how_to_turn_it_off(self):
        body = roadmap_issues.spec_plan_body({"id": "008", "title": "Example"}, "specs/008-example")
        text = " ".join(body.split())
        self.assertIn(
            "Merging closes this issue; the roadmap sync that runs on the merge then unblocks "
            "Phase 1 (if the repository turned that off with `ROADMAP_SYNC_AUTO_APPLY=false`, "
            "run the sync manually with **Apply changes** selected).",
            text,
        )
        self.assertNotIn("next manual roadmap sync run", text)

    def test_body_ends_with_hash_marker_after_the_planning_marker(self):
        body = roadmap_issues.spec_plan_body(ENTRY_008, PATH_008)
        lines = body.rstrip("\n").split("\n")
        self.assertEqual(roadmap_issues.planning_marker("008", "spec-plan"), lines[0])
        self.assertRegex(lines[-1], r"^<!-- speckit-body-sha256: [0-9a-f]{64} -->$")
        self.assertEqual(1, body.count("speckit-body-sha256"))
        self.assertTrue(body.endswith("\n"))


class SpecPlanEditStateTest(unittest.TestCase):
    def state(self, body, entry=ENTRY_008, path=PATH_008):
        return roadmap_issues.spec_plan_edit_state(body, entry, path)

    def test_hash_ignores_ticks_crlf_trailing_whitespace_and_end_blank_lines(self):
        body = roadmap_issues.spec_plan_body(ENTRY_008, PATH_008)
        variants = (
            body.replace("- [ ] Run `speckit-clarify`", "- [x] Run `speckit-clarify`"),
            body.replace("- [ ] Run `speckit-clarify`", "- [X] Run `speckit-clarify`"),
            body.replace("\n", "\r\n"),
            body.replace("answer its questions\n", "answer its questions   \n"),
            "\n\n" + body + "\n\n",
        )
        for variant in variants:
            with self.subTest(variant=variant[:80]):
                self.assertEqual("regenerable", self.state(variant))

    def test_table_of_bodies_with_a_hash_marker(self):
        template = roadmap_issues.spec_plan_body(ENTRY_008, PATH_008)
        stripped = roadmap_issues.strip_body_hash(template)
        cases = {
            "exact template": (template, "regenerable"),
            "tick only": (template.replace("- [ ] Run `speckit-plan`", "- [x] Run `speckit-plan`"), "regenerable"),
            "old wording with its own valid hash": (roadmap_issues.stamp_body_hash(legacy_body("manual-sync")), "regenerable"),
            "user note": (template + "\nAssignee note: waiting for design.\n", "edited"),
            "look-alike item added": (
                template.replace(
                    "- [ ] Run `speckit-plan` (research",
                    "- [ ] Run `speckit-plan` again after review\n- [ ] Run `speckit-plan` (research",
                ),
                "edited",
            ),
            "another look-alike item added": (
                template + "\n- [ ] Ask the user to review and approve the plan before tasks\n",
                "edited",
            ),
            "annotated item": (
                template.replace(
                    "- [ ] Run `speckit-clarify` and answer its questions",
                    "- [x] Run `speckit-clarify` and answer its questions (done by Alice, see thread)",
                ),
                "edited",
            ),
            "deleted template line": (
                template.replace("- [ ] Ask the user to review and approve the spec before planning\n", ""),
                "edited",
            ),
            "rewording after stamping": (template.replace("Run `speckit-plan`", "Run `speckit-plan` now"), "edited"),
        }
        self.assertNotEqual(template, stripped)
        for name, (body, expected) in cases.items():
            with self.subTest(name):
                self.assertEqual(expected, self.state(body))

    def test_look_alike_lines_in_a_body_without_marker_are_edits(self):
        current = roadmap_issues.strip_body_hash(roadmap_issues.spec_plan_body(ENTRY_008, PATH_008))
        for added in (
            "- [ ] Run `speckit-plan` again after review",
            "- [ ] Ask the user to review and approve the plan before tasks",
            "- [x] Run `speckit-clarify` and answer its questions (done by Alice, see thread)",
            "Assignee note: waiting for the design review.",
        ):
            with self.subTest(added):
                self.assertEqual("edited", self.state(current + "\n" + added + "\n"))

    def test_no_marker_current_template_is_regenerable_even_with_ticks(self):
        current = roadmap_issues.strip_body_hash(roadmap_issues.spec_plan_body(ENTRY_008, PATH_008))
        self.assertEqual("regenerable", self.state(current))
        self.assertEqual(
            "regenerable", self.state(current.replace("- [ ] Run `speckit-plan`", "- [x] Run `speckit-plan`"))
        )

    def test_no_marker_body_from_each_legacy_commit_is_regenerable(self):
        for variant in ("initial", "approvals", "purpose", "manual-sync"):
            for entry, path in (
                (ENTRY_008, PATH_008),
                ({"id": "123", "title": "Another {odd} title"}, "specs/123-custom"),
            ):
                with self.subTest(variant=variant, entry=entry["id"]):
                    body = legacy_body(variant, entry, path)
                    self.assertEqual("regenerable", self.state(body, entry, path))
                    self.assertEqual("regenerable", self.state(body.replace("\n", "\r\n"), entry, path))
                    self.assertEqual("regenerable", self.state(body.replace("- [ ]", "- [x]"), entry, path))

    def test_no_marker_legacy_body_with_a_deleted_or_reordered_line_is_regenerable(self):
        lines = legacy_body("manual-sync").split("\n")
        reordered = list(lines)
        reordered[8], reordered[9] = reordered[9], reordered[8]
        deleted = lines[:9] + lines[10:]
        for name, variant in (("deleted", deleted), ("reordered", reordered)):
            with self.subTest(name):
                self.assertNotEqual(lines, variant)
                self.assertEqual("regenerable", self.state("\n".join(variant)))

    def test_no_marker_legacy_body_with_a_note_is_edited(self):
        for variant in ("initial", "approvals", "purpose", "manual-sync"):
            with self.subTest(variant):
                body = legacy_body(variant) + "\nAssignee note: waiting for design.\n"
                self.assertEqual("edited", self.state(body))

    def test_no_marker_body_for_another_roadmap_id_is_edited(self):
        self.assertEqual("edited", self.state(legacy_body("manual-sync", {"id": "009", "title": "Example"})))

    def test_none_and_empty_bodies_are_regenerable(self):
        self.assertEqual("regenerable", self.state(None))
        self.assertEqual("regenerable", self.state(""))

    def test_edited_line_names_the_first_line_outside_the_templates(self):
        body = legacy_body("manual-sync") + "\nFirst note\nSecond note\n"
        self.assertEqual("First note", roadmap_issues.spec_plan_edited_line(body, ENTRY_008, PATH_008))
        template = roadmap_issues.spec_plan_body(ENTRY_008, PATH_008)
        self.assertIsNone(roadmap_issues.spec_plan_edited_line(template, ENTRY_008, PATH_008))
        deleted = template.replace(
            "- `AGENTS.md` and the skills in `.agents/skills/` have the full rules\n", "")
        self.assertIsNone(roadmap_issues.spec_plan_edited_line(deleted, ENTRY_008, PATH_008))

    def test_the_body_points_to_agents_md_and_the_skills_not_the_full_rules(self):
        body = roadmap_issues.spec_plan_body(ENTRY_008, PATH_008)
        self.assertIn("`AGENTS.md` and the skills in `.agents/skills/`", body)
        self.assertNotIn("`AGENTS.md` has the full rules", body)

    def test_a_body_with_the_old_rules_line_is_still_regenerable(self):
        old = roadmap_issues.spec_plan_body(ENTRY_008, PATH_008).replace(
            "- `AGENTS.md` and the skills in `.agents/skills/` have the full rules\n",
            "- `AGENTS.md` has the full rules\n")
        self.assertIsNone(roadmap_issues.spec_plan_edited_line(
            roadmap_issues.strip_body_hash(old), ENTRY_008, PATH_008))

    def test_stamp_replaces_an_existing_hash(self):
        body = roadmap_issues.spec_plan_body(ENTRY_008, PATH_008)
        again = roadmap_issues.stamp_body_hash(body)
        self.assertEqual(body, again)
        self.assertEqual(1, again.count("speckit-body-sha256"))


SECTION = "# Roadmap\n\n## Planned Specs\n\n"


def roadmap_entry(roadmap_id, title, status="planned", depends="", spec_dir=""):
    return f"""### {roadmap_id} — {title}  [status: {status}]

- **Description:** Description for {title}.
- **Outcome:** Outcome for {title}.
- **Depends on:** {depends}
- **Spec dir:** {spec_dir}
"""


ENTRY_910 = (
    "### 910 — T  [status: planned]\n\n- **Description:** D.\n- **Outcome:** O.\n"
    "- **Scope (in):** S.\n- **Depends on:** none\n- **Notes:** N.\n"
)


class RoadmapIssueSyncTest(unittest.TestCase):
    def setUp(self):
        roadmap_issues.WARNED_ISSUES.clear()
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.fake = FakeGitHub()
        self.sleeps = []
        self.write_roadmap(
            roadmap_entry("900", "Planned Feature", depends="901")
            + roadmap_entry("901", "Dependency Feature")
            + roadmap_entry("902", "Needs Information", "needs-info")
            + roadmap_entry("903", "Undecided Feature", "undecided")
            + roadmap_entry("904", "Deferred Feature", "deferred")
            + roadmap_entry("905", "Abandoned Feature", "abandoned")
        )

    def write_roadmap(self, text):
        (self.root / "ROADMAP.md").write_text(SECTION + text, encoding="utf-8")
        (self.root / "specs").mkdir(exist_ok=True)

    def test_non_plan_status_is_rejected_before_any_github_mutation(self):
        self.write_roadmap(
            roadmap_entry("900", "Valid Feature")
            + roadmap_entry("901", "Stale Progress", "implemented")
        )
        with self.assertRaises(SystemExit):
            self.run_sync("--apply")
        self.assertEqual(self.fake.issues, {})

    def assert_exits_untouched(self, breakage, expected):
        self.run_sync("--apply")
        roadmap = self.root / "ROADMAP.md"
        working = roadmap.read_text(encoding="utf-8")
        epic = self.find(roadmap_issues.roadmap_marker("900"))
        before = copy.deepcopy(self.fake.issues)
        self.assertEqual("open", epic["state"])
        mutations_before = list(self.fake.mutations())

        roadmap.write_text(breakage(working), encoding="utf-8")
        with self.assertRaises(SystemExit) as raised:
            self.run_sync("--apply")

        self.assertIn(expected, str(raised.exception))
        self.assertEqual(mutations_before, self.fake.mutations())
        self.assertEqual(before, self.fake.issues)
        self.assertEqual("open", self.find(roadmap_issues.roadmap_marker("900"))["state"])

    def test_unclosed_comment_exits_without_github_calls(self):
        self.assert_exits_untouched(lambda text: text + "<!-- never closed\n", "unclosed HTML comment")

    def test_raw_html_exits_without_github_calls(self):
        self.assert_exits_untouched(lambda text: text + "<div>x</div>\n", "unsupported raw HTML")

    def test_entry_under_archive_exits_without_github_calls(self):
        self.assert_exits_untouched(
            lambda text: text + "\n## Archive\n\n" + ENTRY_910.replace("910", "906"),
            "outside Planned Specs",
        )

    def test_planned_completed_epic_is_not_reopened_or_duplicated(self):
        self.run_sync("--apply", "--id", "900")
        issue = self.find(roadmap_issues.roadmap_marker("900"))
        issue["state"] = "closed"
        issue["state_reason"] = "completed"
        numbers = set(self.fake.issues)
        self.run_sync("--apply", "--id", "900")
        self.assertEqual(set(self.fake.issues), numbers)
        self.assertEqual(issue["state"], "closed")
        self.assertEqual(issue["state_reason"], "completed")

    def test_board_workflows_use_configured_owner_and_scoped_token(self):
        root = Path(__file__).parent.parent / ".github"
        action = (root / "actions/board-token/action.yml").read_text(encoding="utf-8")
        self.assertIn("owner: ${{ steps.project-config.outputs.owner }}", action)
        self.assertNotRegex(action, r"owner: (?!\$\{\{)")
        self.assertIn("permission-issues: read", action)
        self.assertIn("permission-organization-projects: write", action)
        self.assertIn("--repository-owner", action)
        self.assertIn("repositories: ${{ steps.repo.outputs.name }}", action)
        for name in ("sync-roadmap-issues.yml", "sync-phase-issues.yml"):
            with self.subTest(workflow=name):
                content = (root / "workflows" / name).read_text(encoding="utf-8")
                self.assertIn("uses: ./.github/actions/board-token", content)
                self.assertIn("secrets.PROJECT_STATUS_APP_ID", content)
                self.assertIn("secrets.PROJECT_BOARD_APP_PRIVATE_KEY", content)

    def test_read_only_roadmap_previews_use_separate_concurrency_group(self):
        workflow = (
            Path(__file__).parent.parent / ".github/workflows/sync-roadmap-issues.yml"
        ).read_text(encoding="utf-8")
        self.assertIn("'issue-sync-preview'", workflow)
        self.assertIn("'issue-sync-roadmap'", workflow)
        self.assertIn("inputs.apply == true", workflow)

    def test_project_defaults_come_from_shared_context(self):
        project_owner = "configured-org"
        project_number = 42
        self.fake.project_owner = project_owner
        self.fake.project_number = project_number
        context = {"github_project": {"owner": project_owner, "number": project_number}}

        with patch.object(sync_task_issues.project_context, "load_context", return_value=context):
            _, output = self.run_sync("--id", "900", skip_project=False)

        self.assertIn(f"to project {project_owner}/{project_number}", output)

    def run_sync(self, *argv, skip_project=True):
        output = io.StringIO()
        command = list(argv)
        if skip_project:
            command.insert(0, "--skip-project")
        context = self.root / "project-context.toml"
        context.write_text(
            '[project]\nname = "Example"\ndescription = "An example project"\n\n'
            '[github_project]\nowner = "example-org"\nnumber = 123\n\n'
            '[review]\nrequired_approvals = 0\n',
            encoding="utf-8",
        )
        with (
            patch.object(sync_task_issues.project_context, "DEFAULT_CONFIG", context),
            patch.object(sync_task_issues, "ROOT", self.root),
            patch.object(sync_task_issues, "origin_repo", return_value=(OWNER, REPO)),
            patch.object(sync_task_issues, "gh", self.fake),
            patch.object(sync_roadmap_issues.time, "sleep", self.sleeps.append),
            contextlib.redirect_stdout(output),
        ):
            result = sync_roadmap_issues.main(command)
        return result, output.getvalue()

    def find(self, marker):
        matches = [issue for issue in self.fake.issues.values() if marker in (issue["body"] or "")]
        self.assertEqual(1, len(matches), matches)
        return matches[0]

    def phase1(self, roadmap_id="900", slug=None):
        marker = roadmap_issues.phase_marker(
            f"specs/{roadmap_id}-{slug or 'planned-feature'}", "phase-1"
        )
        return self.find(marker)

    def materialized_phases(self):
        self.run_sync("--id", "900", "--apply")
        feature_path = "specs/900-planned-feature"
        feature_dir = self.root / feature_path
        feature_dir.mkdir(parents=True, exist_ok=True)
        (feature_dir / "tasks.md").write_text(
            "# Tasks: Planned Feature\n\n"
            "## Phase 1: Setup\n\n- [ ] T001 Setup\n\n"
            "## Phase 2: Delivery\n\n- [ ] T002 Deliver\n",
            encoding="utf-8",
        )
        phase2 = self.fake.add_issue(
            4,
            roadmap_issues.phase_marker(feature_path, "phase-2")
            + "\n"
            + roadmap_issues.roadmap_phase_marker("900", "phase-2"),
            title="Phase 2: Delivery",
            label="Story",
        )
        return self.phase1(), phase2

    def test_planned_creates_epic_spec_plan_and_provisional_phase_1(self):
        self.run_sync("--apply")

        epic = self.find(roadmap_issues.roadmap_marker("900"))
        spec_plan = self.find(roadmap_issues.planning_marker("900", "spec-plan"))
        phase1 = self.phase1()
        self.assertEqual("Epic", epic["labels"][0])
        self.assertCountEqual(["Planning"], spec_plan["labels"])
        self.assertEqual(["Story"], phase1["labels"])
        self.assertEqual("900 · Phase 1: Kickoff — Planned Feature", phase1["title"])
        self.assertIn(
            roadmap_issues.roadmap_phase_marker("900", "phase-1"), phase1["body"]
        )
        self.assertEqual(epic["number"], self.fake.parents[spec_plan["number"]])
        self.assertEqual(epic["number"], self.fake.parents[phase1["number"]])
        self.assertEqual({spec_plan["number"]}, self.fake.blockers[phase1["number"]])
        self.assertNotIn(spec_plan["number"], self.fake.blockers.get(epic["number"], set()))
        self.assertIn(f"#{spec_plan['number']}", epic["body"])
        self.assertFalse(any(roadmap_issues.planning_marker("900", "tasks") in i["body"]
                             for i in self.fake.issues.values()))
        self.assertEqual(3 + 0, len([i for i in self.fake.issues.values()
                                     if "900" in i["body"] or "specs/900" in i["body"]]))
        self.assertEqual({self.find(roadmap_issues.roadmap_marker("901"))["number"]},
                         self.fake.blockers[epic["number"]])

    def test_provisional_phase_title_starts_with_the_roadmap_id(self):
        entry = {"id": "007", "title": "Board views"}

        self.assertEqual(
            "007 \u00b7 Phase 1: Kickoff \u2014 Board views",
            roadmap_issues.provisional_phase_title(entry),
        )

    def test_open_provisional_phase_1_with_old_title_is_retitled_on_one_dry_run_line(self):
        self.run_sync("--id", "900", "--apply")
        phase1 = self.phase1()
        phase1["title"] = "Phase 1: Kickoff \u2014 Planned Feature"

        result, output = self.run_sync("--id", "900")

        self.assertEqual(0, result)
        line = (
            f"[dry-run] update #{phase1['number']} (provisional Phase 1): "
            "title \u2192 900 \u00b7 Phase 1: Kickoff \u2014 Planned Feature"
        )
        self.assertEqual(1, output.count(line))
        self.assertEqual("Phase 1: Kickoff \u2014 Planned Feature", phase1["title"])

        self.run_sync("--id", "900", "--apply")
        self.assertEqual("900 \u00b7 Phase 1: Kickoff \u2014 Planned Feature", phase1["title"])

    def test_provisional_phase_1_body_describes_when_the_blocker_is_removed(self):
        self.run_sync("--apply")
        body = self.phase1()["body"]
        self.assertNotIn("automatic apply", body)
        self.assertNotIn("dry-run rollout", body)
        self.assertIn(
            "The roadmap sync removes the blocker after that merge, in the run on the push to the "
            "default branch, or in a manual run with **Apply changes** selected when the "
            "repository variable `ROADMAP_SYNC_AUTO_APPLY` is `false`; daily runs only preview.",
            " ".join(body.split()),
        )

    def test_existing_provisional_phase_1_with_old_body_is_updated_only_on_apply(self):
        self.run_sync("--id", "900", "--apply")
        phase1 = self.phase1()
        old_body = phase1["body"].replace(
            "The roadmap sync removes the blocker after that merge",
            "The blocker is removed automatically after a run",
        )
        phase1["body"] = old_body

        result, output = self.run_sync("--id", "900")
        self.assertEqual(0, result)
        self.assertIn(f"update #{phase1['number']} (provisional Phase 1)", output)
        self.assertEqual(old_body, phase1["body"])

        self.run_sync("--id", "900", "--apply")
        self.assertNotEqual(old_body, phase1["body"])
        self.assertIn("The roadmap sync removes the blocker after that merge", phase1["body"])

    def test_existing_spec_plan_issue_with_old_body_is_updated_only_on_apply(self):
        self.run_sync("--id", "900", "--apply")
        spec_plan = self.find(roadmap_issues.planning_marker("900", "spec-plan"))
        old_body = roadmap_issues.stamp_body_hash(
            spec_plan["body"].replace(
                "Merging closes this issue; the roadmap sync that runs on the merge then unblocks Phase 1",
                "Merging closes this issue and unblocks Phase 1.",
            )
        )
        self.assertNotEqual(spec_plan["body"], old_body)
        spec_plan["body"] = old_body

        result, output = self.run_sync("--id", "900")
        self.assertEqual(0, result)
        self.assertIn(f"update #{spec_plan['number']} (spec-plan)", output)
        self.assertEqual(old_body, spec_plan["body"])

        self.run_sync("--id", "900", "--apply")
        self.assertNotEqual(old_body, spec_plan["body"])
        self.assertNotIn("Merging closes this issue and unblocks Phase 1.", spec_plan["body"])
        expected = roadmap_issues.spec_plan_body(
            {"id": "900", "title": "Planned Feature"}, "specs/900-planned-feature"
        )
        self.assertEqual(expected.strip(), spec_plan["body"].strip())

    def test_ticked_spec_plan_checklist_is_not_updated(self):
        self.run_sync("--id", "900", "--apply")
        spec_plan = self.find(roadmap_issues.planning_marker("900", "spec-plan"))
        spec_plan["body"] = spec_plan["body"].replace("- [ ] Run `speckit-clarify`", "- [x] Run `speckit-clarify`")
        ticked = spec_plan["body"]
        self.assertIn("- [x] Run `speckit-clarify`", ticked)

        result, output = self.run_sync("--id", "900")
        self.assertEqual(0, result)
        self.assertNotIn(f"update #{spec_plan['number']} (spec-plan)", output)
        self.run_sync("--id", "900", "--apply")
        self.assertEqual(ticked, spec_plan["body"])

    def test_spec_plan_rewrite_keeps_ticks_of_unchanged_items(self):
        self.run_sync("--id", "900", "--apply")
        spec_plan = self.find(roadmap_issues.planning_marker("900", "spec-plan"))
        body = spec_plan["body"].replace("- [ ] Run `speckit-clarify`", "- [x] Run `speckit-clarify`")
        body = roadmap_issues.stamp_body_hash(
            body.replace(
                "Merging closes this issue; the roadmap sync that runs on the merge then unblocks Phase 1",
                "Merging closes this issue and unblocks Phase 1.",
            )
        )
        spec_plan["body"] = body

        self.run_sync("--id", "900", "--apply")
        self.assertIn("- [x] Run `speckit-clarify`", spec_plan["body"])
        self.assertNotIn("Merging closes this issue and unblocks Phase 1.", spec_plan["body"])
        self.assertIn("then unblocks Phase 1", spec_plan["body"])

        _, output = self.run_sync("--id", "900", "--apply")
        self.assertNotIn("warning", output)
        self.assertNotIn("update #", output)

    def test_spec_plan_with_a_ticked_item_the_new_template_words_differently_is_left_unchanged(self):
        self.run_sync("--id", "900", "--apply")
        spec_plan = self.find(roadmap_issues.planning_marker("900", "spec-plan"))
        body = legacy_body(
            "initial", {"id": "900", "title": "Planned Feature"}, "specs/900-planned-feature"
        ).replace("- [ ] `speckit-plan`", "- [x] `speckit-plan`")
        spec_plan["body"] = body
        title = spec_plan["title"]

        for args in (("--id", "900"), ("--id", "900", "--apply")):
            result, output = self.run_sync(*args)
            self.assertEqual(0, result)
            self.assertIn(
                f"warning: #{spec_plan['number']} (spec-plan) has a ticked item that the new "
                "template words differently ('- [x] `speckit-plan` (research, data model, "
                "contracts, qu...'); leaving title and body unchanged. Untick it or finish "
                "the step so the sync can update the issue.",
                output,
            )
            self.assertNotIn(f"update #{spec_plan['number']} (spec-plan)", output)
            self.assertEqual(body, spec_plan["body"])
            self.assertEqual(title, spec_plan["title"])

    def test_unedited_body_with_a_changed_title_gets_the_title_restored(self):
        self.run_sync("--id", "900", "--apply")
        spec_plan = self.find(roadmap_issues.planning_marker("900", "spec-plan"))
        spec_plan["title"] = "something else"

        _, output = self.run_sync("--id", "900")
        self.assertIn(f"update #{spec_plan['number']} (spec-plan)", output)
        self.assertEqual("something else", spec_plan["title"])
        self.run_sync("--id", "900", "--apply")
        self.assertEqual("SPEC: 900 Create and approve spec and plan", spec_plan["title"])

    def test_dry_run_previews_the_update_of_a_deferred_spec_plan_it_would_reopen(self):
        self.run_sync("--id", "900", "--apply")
        spec_plan = self.find(roadmap_issues.planning_marker("900", "spec-plan"))
        spec_plan["title"] = "something else"
        spec_plan["state"] = "closed"
        spec_plan["state_reason"] = "not_planned"

        _, output = self.run_sync("--id", "900")
        self.assertIn(f"reopen deferred issue #{spec_plan['number']}", output)
        self.assertIn(f"update #{spec_plan['number']} (spec-plan)", output)
        self.assertEqual("closed", spec_plan["state"])

    def test_spec_plan_with_user_note_is_left_unchanged_and_warned(self):
        self.run_sync("--id", "900", "--apply")
        spec_plan = self.find(roadmap_issues.planning_marker("900", "spec-plan"))
        body = spec_plan["body"] + "\nAssignee note: waiting for the design review on Thursday.\n"
        spec_plan["body"] = body

        for args in (("--id", "900"), ("--id", "900", "--apply")):
            result, output = self.run_sync(*args)
            self.assertEqual(0, result)
            self.assertIn(
                f"warning: #{spec_plan['number']} (spec-plan) was edited (first line outside the "
                "template: 'Assignee note: waiting for the design review on Thursday.'); leaving "
                "title and body unchanged. Move notes to a comment so the sync can update the issue.",
                output,
            )
            self.assertNotIn(f"update #{spec_plan['number']} (spec-plan)", output)
            self.assertEqual(body, spec_plan["body"])

    def test_edited_spec_plan_title_is_left_unchanged_too(self):
        self.run_sync("--id", "900", "--apply")
        spec_plan = self.find(roadmap_issues.planning_marker("900", "spec-plan"))
        spec_plan["body"] += "\nAssignee note: waiting.\n"
        spec_plan["title"] = "SPEC: 900 My own title"

        self.run_sync("--id", "900", "--apply")
        self.assertEqual("SPEC: 900 My own title", spec_plan["title"])

    def test_spec_plan_without_hash_marker_from_an_older_template_is_updated(self):
        self.run_sync("--id", "900", "--apply")
        spec_plan = self.find(roadmap_issues.planning_marker("900", "spec-plan"))
        old_body = legacy_body(
            "initial", {"id": "900", "title": "Planned Feature"}, "specs/900-planned-feature"
        ).replace("\n", "\r\n")
        spec_plan["body"] = old_body

        result, output = self.run_sync("--id", "900")
        self.assertEqual(0, result)
        self.assertIn(f"update #{spec_plan['number']} (spec-plan)", output)
        self.assertNotIn("warning", output)

        self.run_sync("--id", "900", "--apply")
        self.assertIn("speckit-body-sha256", spec_plan["body"])
        self.assertIn("**Purpose:**", spec_plan["body"])

    def test_spec_plan_without_hash_marker_and_with_a_note_is_left_unchanged(self):
        self.run_sync("--id", "900", "--apply")
        spec_plan = self.find(roadmap_issues.planning_marker("900", "spec-plan"))
        body = legacy_body(
            "manual-sync", {"id": "900", "title": "Planned Feature"}, "specs/900-planned-feature"
        ) + "\nAssignee note: waiting.\n"
        spec_plan["body"] = body

        _, output = self.run_sync("--id", "900", "--apply")
        self.assertIn("was edited (first line outside the template: 'Assignee note: waiting.')", output)
        self.assertEqual(body, spec_plan["body"])

    def test_warning_truncates_a_long_offending_line(self):
        self.run_sync("--id", "900", "--apply")
        spec_plan = self.find(roadmap_issues.planning_marker("900", "spec-plan"))
        spec_plan["body"] += "\n" + "x" * 100 + "\n"

        _, output = self.run_sync("--id", "900")
        self.assertIn("'" + "x" * 57 + "...'", output)
        self.assertNotIn("x" * 61, output)

    def test_spec_plan_with_a_deleted_template_line_is_left_unchanged_and_warned(self):
        self.run_sync("--id", "900", "--apply")
        spec_plan = self.find(roadmap_issues.planning_marker("900", "spec-plan"))
        body = spec_plan["body"].replace(
            "- `AGENTS.md` and the skills in `.agents/skills/` have the full rules\n", "")
        spec_plan["body"] = body

        _, output = self.run_sync("--id", "900", "--apply")
        self.assertIn(f"warning: #{spec_plan['number']} (spec-plan) was edited", output)
        self.assertIn("Move notes to a comment", output)
        self.assertEqual(body, spec_plan["body"])

    def test_spec_plan_with_user_added_ticked_item_is_left_unchanged(self):
        self.run_sync("--id", "900", "--apply")
        spec_plan = self.find(roadmap_issues.planning_marker("900", "spec-plan"))
        body = spec_plan["body"] + "\n- [x] Book the review meeting\n"
        spec_plan["body"] = body

        result, output = self.run_sync("--id", "900", "--apply")
        self.assertEqual(0, result)
        self.assertIn("'- [x] Book the review meeting'", output)
        self.assertEqual(body, spec_plan["body"])

    def test_closed_spec_plan_issue_keeps_its_body(self):
        self.run_sync("--id", "900", "--apply")
        spec_plan = self.find(roadmap_issues.planning_marker("900", "spec-plan"))
        spec_plan["body"] = spec_plan["body"] + "\nold"
        spec_plan["state"] = "closed"
        spec_plan["state_reason"] = "completed"
        old_body = spec_plan["body"]

        _, output = self.run_sync("--id", "900", "--apply")
        self.assertEqual(old_body, spec_plan["body"])
        self.assertNotIn("warning", output)

    def test_sync_renders_wrapped_fields_and_updates_existing_epic_body(self):
        self.write_roadmap(WRAPPED_ENTRY)
        self.run_sync("--apply")
        epic = self.find(roadmap_issues.roadmap_marker("910"))
        self.assertIn("wraps onto a second line and a third line.", epic["body"])
        self.assertIn("- **Notes:** Note start note end.", epic["body"])

        self.write_roadmap(WRAPPED_ENTRY.replace("note end.", "revised ending."))
        self.run_sync("--apply")

        epic = self.find(roadmap_issues.roadmap_marker("910"))
        self.assertIn("- **Notes:** Note start revised ending.", epic["body"])
        self.assertNotIn("note end.", epic["body"])

    def test_existing_epic_with_old_completion_wording_is_rewritten_on_apply(self):
        self.run_sync("--id", "900", "--apply")
        epic = self.find(roadmap_issues.roadmap_marker("900"))
        epic["body"] = epic["body"].replace("The Phase sync closes", "The task sync closes")
        self.assertIn("The task sync closes this epic", epic["body"])

        self.run_sync("--id", "900", "--apply")

        epic = self.find(roadmap_issues.roadmap_marker("900"))
        self.assertIn("The Phase sync closes this epic", epic["body"])
        self.assertNotIn("task sync", epic["body"])

    def test_renamed_roadmap_entry_keeps_the_provisional_phase_1_issue(self):
        self.run_sync("--id", "900", "--apply")
        original_phase1 = self.phase1()
        self.write_roadmap(roadmap_entry("900", "Renamed Feature"))

        self.run_sync("--id", "900", "--apply")

        self.assertEqual(3, len(self.fake.issues))
        self.assertEqual(original_phase1["number"], self.phase1("900", "renamed-feature")["number"])
        self.assertEqual("900 · Phase 1: Kickoff — Renamed Feature", original_phase1["title"])
        self.assertIn(
            roadmap_issues.roadmap_phase_marker("900", "phase-1"), original_phase1["body"]
        )

    def test_needs_info_creates_only_labeled_epic(self):
        self.run_sync("--id", "902", "--apply")

        epic = self.find(roadmap_issues.roadmap_marker("902"))
        self.assertCountEqual(["Epic", "needs-info"], epic["labels"])
        self.assertNotIn(roadmap_issues.planning_marker("902", "spec-plan"), epic["body"])
        self.assertFalse(any(roadmap_issues.planning_marker("902", key) in issue["body"]
                             for issue in self.fake.issues.values()
                             for key, _ in roadmap_issues.PLANNING))

    def test_needs_info_to_planned_adds_planning_and_removes_label(self):
        self.run_sync("--id", "902", "--apply")
        epic = self.find(roadmap_issues.roadmap_marker("902"))
        self.write_roadmap(roadmap_entry("902", "Needs Information"))

        self.run_sync("--id", "902", "--apply")

        self.assertNotIn("needs-info", epic["labels"])
        self.find(roadmap_issues.planning_marker("902", "spec-plan"))
        self.phase1("902", "needs-information")

    def test_needs_info_rerun_is_idempotent(self):
        self.run_sync("--id", "902", "--apply")
        self.fake.calls.clear()

        self.run_sync("--id", "902", "--apply")

        self.assertEqual([], self.fake.mutations())

    def test_undecided_does_not_create_or_change_issues(self):
        self.fake.add_issue(1, f"{roadmap_issues.roadmap_marker('903')}\nexisting")

        self.run_sync("--id", "903", "--apply")

        self.assertEqual([], self.fake.mutations())
        self.assertEqual("open", self.fake.issues[1]["state"])

    def test_deferred_reopens_not_planned_issues_when_entry_returns_to_planned(self):
        self.write_roadmap(roadmap_entry("900", "Planned Feature", "deferred"))
        self.fake.add_issue(
            1, f"{roadmap_issues.roadmap_marker('900')}\nbody", title="Feature: 900 Planned Feature",
            state="closed", state_reason="not_planned",
        )

        self.run_sync("--id", "900", "--apply")
        self.write_roadmap(roadmap_entry("900", "Planned Feature"))
        self.run_sync("--id", "900", "--apply")

        self.assertEqual("open", self.fake.issues[1]["state"])
        self.find(roadmap_issues.planning_marker("900", "spec-plan"))

    def test_abandoned_entry_is_not_reopened(self):
        self.fake.add_issue(
            1, f"{roadmap_issues.roadmap_marker('900')}\nbody", title="Feature: 900 Planned Feature",
            state="closed", state_reason="not_planned", labels=["abandoned"],
        )
        self.write_roadmap(roadmap_entry("900", "Planned Feature"))

        _, output = self.run_sync("--id", "900", "--apply")

        self.assertEqual("closed", self.fake.issues[1]["state"])
        self.assertIn("will not be reopened automatically", output)
        self.assertFalse(any(roadmap_issues.planning_marker("900", key) in issue["body"]
                             for issue in self.fake.issues.values()
                             for key, _ in roadmap_issues.PLANNING))

    def test_issue_with_only_a_feature_path_marker_is_not_an_epic(self):
        self.fake.add_issue(
            1, "<!-- speckit-feature: specs/900-planned-feature -->\nOther", label="Epic"
        )

        result, output = self.run_sync("--id", "900")

        self.assertEqual(0, result)
        self.assertIn("[dry-run] create Feature: 900 Planned Feature", output)

    def test_deferred_and_abandoned_close_with_comment_and_label(self):
        self.write_roadmap(
            roadmap_entry("904", "Deferred Feature", "deferred")
            + roadmap_entry("905", "Abandoned Feature", "abandoned")
        )
        self.fake.add_issue(1, f"{roadmap_issues.roadmap_marker('904')}\nbody")
        self.fake.add_issue(2, f"{roadmap_issues.roadmap_marker('905')}\nbody")
        self.fake.add_issue(
            3, f"{roadmap_issues.planning_marker('905', 'spec-plan')}\nbody"
        )
        self.fake.add_issue(
            4, f"{roadmap_issues.phase_marker('specs/905-abandoned-feature', 'phase-1')}\nbody"
        )

        self.run_sync("--apply")

        self.assertEqual(("closed", "not_planned"),
                         (self.fake.issues[1]["state"], self.fake.issues[1]["state_reason"]))
        self.assertIn("abandoned", self.fake.issues[2]["labels"])
        self.assertIn("abandoned", self.fake.issues[3]["labels"])
        self.assertIn("abandoned", self.fake.issues[4]["labels"])
        self.assertEqual("not_planned", self.fake.issues[4]["state_reason"])
        comments = [call for call in self.fake.calls if call[:3] == ("api", "-X", "POST")
                    and "/comments" in call[3]]
        self.assertEqual(4, len(comments))

    def test_lifecycle_comment_is_not_duplicated_when_close_fails(self):
        self.write_roadmap(roadmap_entry("904", "Deferred Feature", "deferred"))
        self.fake.add_issue(1, f"{roadmap_issues.roadmap_marker('904')}\nbody")
        failed_once = False

        def fail_close_once(args):
            nonlocal failed_once
            if (
                not failed_once
                and args[:3] == ("api", "-X", "PATCH")
                and args[3] == "repos/o/r/issues/1"
                and "state=closed" in args
            ):
                failed_once = True
                return True
            return False

        self.fake.fail_on = fail_close_once
        with self.assertRaises(SystemExit):
            self.run_sync("--apply")
        self.assertEqual(1, len(self.fake.comments[1]))
        self.fake.fail_on = None

        self.run_sync("--apply")

        self.assertEqual(1, len(self.fake.comments[1]))
        self.assertEqual("closed", self.fake.issues[1]["state"])

    def test_removed_roadmap_entries_are_abandoned(self):
        self.write_roadmap("")
        self.fake.add_issue(1, f"{roadmap_issues.roadmap_marker('900')}\nbody")

        _, output = self.run_sync("--apply")

        self.assertIn("entry 900 was removed", output)
        self.assertIn("abandoned", self.fake.issues[1]["labels"])
        self.assertEqual("not_planned", self.fake.issues[1]["state_reason"])

    def test_removed_entry_retires_all_materialized_phases(self):
        phases = self.materialized_phases()
        self.write_roadmap("")

        self.run_sync("--apply")

        for phase in phases:
            self.assertEqual(("closed", "not_planned"), (
                phase["state"], phase["state_reason"]
            ))
            self.assertIn("abandoned", phase["labels"])
            self.assertIn(sync_task_issues.PHASE_RETIRED_MARKER, phase["body"])

    def test_needs_info_pauses_and_reopens_existing_phases(self):
        phases = self.materialized_phases()
        self.write_roadmap(roadmap_entry("900", "Planned Feature", "needs-info"))

        self.run_sync("--id", "900", "--apply")

        for phase in phases:
            self.assertEqual(("closed", "not_planned"), (
                phase["state"], phase["state_reason"]
            ))
            self.assertIn(sync_task_issues.PHASE_PAUSED_MARKER, phase["body"])

        self.write_roadmap(roadmap_entry("900", "Planned Feature"))
        self.run_sync("--id", "900", "--apply")

        for phase in phases:
            self.assertEqual("open", phase["state"])

    def test_unowned_blocked_by_link_is_preserved(self):
        self.write_roadmap(roadmap_entry("900", "Planned Feature"))
        self.fake.add_issue(1, f"{roadmap_issues.roadmap_marker('900')}\nbody")
        self.fake.add_issue(999, "manual blocker")
        self.fake.blockers[1] = {999}

        self.run_sync("--id", "900", "--apply")

        self.assertIn(999, self.fake.blockers[1])

    def test_removed_roadmap_dependency_is_deleted_but_unowned_link_remains(self):
        self.write_roadmap(
            roadmap_entry("900", "Planned Feature")
            + roadmap_entry("901", "Dependency Feature")
        )
        self.fake.add_issue(1, f"{roadmap_issues.roadmap_marker('900')}\nbody")
        self.fake.add_issue(2, f"{roadmap_issues.roadmap_marker('901')}\nbody")
        self.fake.add_issue(999, "manual blocker")
        self.fake.blockers[1] = {2, 999}

        self.run_sync("--apply")

        self.assertEqual({999}, self.fake.blockers[1])

    def test_rerun_is_idempotent(self):
        self.write_roadmap(roadmap_entry("900", "Planned Feature"))
        self.run_sync("--id", "900", "--apply")
        self.fake.calls.clear()

        self.run_sync("--id", "900", "--apply")

        self.assertEqual([], self.fake.mutations())

    def test_apply_stops_if_created_issues_are_not_visible(self):
        with (
            patch.object(sync_task_issues, "load_issues", return_value=[]),
            patch.object(sync_task_issues, "fetch_issue", return_value=None),
        ):
            with self.assertRaisesRegex(SystemExit, "did not become visible in time.*rerun"):
                self.run_sync("--id", "900", "--apply")

        self.assertEqual(3, len(self.fake.created()))  # epic, spec-plan and Phase 1
        # Waits about a minute in total, so a lagging listing does not fail the run.
        waited = sum(delay for delay in self.sleeps if delay >= 1)
        self.assertGreaterEqual(waited, 55)
        self.assertLessEqual(waited, 90)

    def test_apply_links_issues_when_the_listing_lags_for_a_while(self):
        real_load = sync_task_issues.load_issues
        calls = []

        def lagging_load(api):
            calls.append(api)
            # The initial read, then the first reloads still miss the created issues.
            return [] if 2 <= len(calls) <= 8 else real_load(api)

        with (
            patch.object(sync_task_issues, "load_issues", lagging_load),
            patch.object(sync_task_issues, "fetch_issue", return_value=None),
        ):
            result, _ = self.run_sync("--id", "900", "--apply")

        self.assertEqual(0, result)
        self.assertEqual(3, len(self.fake.created()))
        self.assertEqual(2, len(self.fake.parents))  # planning issue and Phase 1 under the epic

    def test_apply_completes_when_the_listing_never_shows_the_created_issues(self):
        # The issues returned by the create calls are fetched by number (strongly consistent) and
        # merged into the reloaded list, so a listing that lags forever does not matter.
        with patch.object(sync_task_issues, "load_issues", return_value=[]):
            result, _ = self.run_sync("--id", "900", "--apply")

        self.assertEqual(0, result)
        self.assertEqual(3, len(self.fake.created()))
        self.assertEqual(2, len(self.fake.parents))
        self.assertEqual([], [s for s in self.sleeps if s >= 1])

    def test_report_sync_state_prints_whether_a_roadmap_epic_exists(self):
        _, output = self.run_sync("--report-sync-state")
        self.assertIn("Roadmap Epic exists: no", output)
        self.fake.add_issue(1, f"{roadmap_issues.roadmap_marker('901')}\nbody")
        _, output = self.run_sync("--report-sync-state")
        self.assertIn("Roadmap Epic exists: yes", output)
        self.assertEqual([], self.fake.mutations())

    def run_task_sync(self, feature):
        output = io.StringIO()
        with (
            patch.object(sync_task_issues, "ROOT", self.root.resolve()),
            patch.object(sync_task_issues, "origin_repo", return_value=(OWNER, REPO)),
            patch.object(sync_task_issues, "gh", self.fake),
            patch.object(sync_task_issues.time, "sleep"),
            contextlib.redirect_stdout(output),
        ):
            try:
                result = sync_task_issues.main(["--feature", feature, "--apply", "--skip-project"])
            except SystemExit as error:
                result = error.code
        return result, output.getvalue()

    def write_feature(self, name, tasks=True):
        directory = self.root / "specs" / name
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "spec.md").write_text("# Spec\n", encoding="utf-8")
        (directory / "plan.md").write_text("# Plan\n", encoding="utf-8")
        if tasks:
            (directory / "tasks.md").write_text(
                "# Tasks: Planned Feature\n\n## Phase 1: Setup\n\n- [ ] T001 Do it\n", encoding="utf-8"
            )

    def test_the_task_sync_renders_the_same_epic_body_as_the_roadmap_sync(self):
        # One merge starts both syncs; they must not keep rewriting the Epic body.
        self.write_feature("900-planned-feature")
        self.run_sync("--id", "900", "--apply")
        epic = self.find(roadmap_issues.roadmap_marker("900"))
        body = epic["body"]
        self.assertIn("spec.md", body)

        result, _ = self.run_task_sync("specs/900-planned-feature")

        self.assertEqual(0, result)
        self.assertEqual(body, epic["body"])

    def test_the_two_syncs_agree_when_several_spec_directories_exist_for_one_entry(self):
        self.write_feature("900-planned-feature")
        self.write_feature("900-renamed-feature")
        self.run_sync("--id", "900", "--apply")
        epic = self.find(roadmap_issues.roadmap_marker("900"))
        body = epic["body"]

        for feature in ("specs/900-planned-feature", "specs/900-renamed-feature"):
            with self.subTest(feature=feature):
                result, _ = self.run_task_sync(feature)
                self.assertEqual(0, result)
                self.assertEqual(body, epic["body"])

    def test_an_uninitialised_repository_reports_that_no_epic_exists(self):
        with patch.object(sync_task_issues.project_context, "bootstrap_state", return_value="uninitialized"):
            result, output = self.run_sync("--report-sync-state")

        self.assertEqual(0, result)
        self.assertIn("Roadmap Epic exists: no", output)
        self.assertEqual([], self.fake.mutations())

    def test_the_state_line_is_not_printed_unless_asked(self):
        _, output = self.run_sync()
        self.assertNotIn("Roadmap Epic exists", output)

    def test_apply_if_synced_stays_a_preview_before_the_first_sync(self):
        result, output = self.run_sync("--apply-if-synced")

        self.assertEqual(0, result)
        self.assertIn("first roadmap sync is a manual, reviewed step", output)
        self.assertIn("dry run", output)
        self.assertIn("[dry-run] create Feature: 900 Planned Feature", output)
        self.assertEqual([], self.fake.mutations())

    def test_apply_if_synced_applies_once_a_roadmap_epic_exists(self):
        self.fake.add_issue(1, f"{roadmap_issues.roadmap_marker('901')}\nbody")

        result, output = self.run_sync("--apply-if-synced")

        self.assertEqual(0, result)
        self.assertIn("(apply;", output)
        self.assertNotIn("first roadmap sync", output)
        self.assertTrue(self.fake.created())

    def test_apply_if_synced_ignores_a_marker_from_an_outsider(self):
        self.fake.add_issue(
            1,
            f"{roadmap_issues.roadmap_marker('901')}\nbody",
            author="stranger",
            author_association="NONE",
            label=None,
        )

        _, output = self.run_sync("--apply-if-synced")

        self.assertIn("first roadmap sync is a manual, reviewed step", output)
        self.assertEqual([], self.fake.mutations())

    def test_dry_run_does_not_make_mutating_github_calls(self):
        result, output = self.run_sync("--id", "900")

        self.assertEqual(0, result)
        self.assertIn("[dry-run] create Feature: 900 Planned Feature", output)
        self.assertIn("spec-plan planning issue for 900 a sub-issue", output)
        self.assertIn("create 900 · Phase 1: Kickoff — Planned Feature", output)
        self.assertIn("provisional Phase 1 for 900 a sub-issue of its epic", output)
        self.assertIn("provisional Phase 1 for 900 blocked by its spec-plan issue", output)
        self.assertNotIn("tasks planning", output)
        self.assertIn("no tracked epic for dependency 901", output)
        self.assertNotIn("make new epic for 900 blocked by new epic for 901", output)
        self.assertEqual([], self.fake.mutations())

    def test_full_dry_run_previews_links_to_epics_created_in_same_run(self):
        self.write_roadmap(
            roadmap_entry("900", "Planned Feature", depends="901")
            + roadmap_entry("901", "Dependency Feature")
        )
        self.fake.add_issue(1, f"{roadmap_issues.roadmap_marker('900')}\nexisting")

        _, output = self.run_sync()

        self.assertIn("make epic for 900 blocked by new epic for 901", output)

    def test_dry_run_does_not_preview_epic_for_undecided_dependency(self):
        roadmap = (
            roadmap_entry("900", "Planned Feature", depends="903")
            + roadmap_entry("903", "Undecided Feature", "undecided")
        )
        self.write_roadmap(roadmap)

        for existing_epic in (False, True):
            with self.subTest(existing_epic=existing_epic):
                self.fake = FakeGitHub()
                if existing_epic:
                    self.fake.add_issue(
                        1, f"{roadmap_issues.roadmap_marker('900')}\nexisting"
                    )

                _, output = self.run_sync()

                self.assertNotIn("blocked by new epic for 903", output)
                self.assertIn("no tracked epic for dependency 903", output)

    def test_dry_run_previews_project_items_for_issues_not_yet_created(self):
        _, output = self.run_sync("--id", "900", skip_project=False)

        self.assertIn("add the roadmap Epic for 900 to project", output)
        self.assertIn("set Roadmap order for 900 roadmap Epic to 1", output)
        self.assertIn("add planning issues for 900 to project", output)
        self.assertIn("add provisional Phase 1 for 900 to project example-org/123 as Planned", output)

    def test_closed_completed_issues_are_never_mutated(self):
        self.write_roadmap(roadmap_entry("900", "Planned Feature", "abandoned"))
        self.fake.add_issue(
            1,
            f"{roadmap_issues.roadmap_marker('900')}\nbody",
            state="closed",
            state_reason="completed",
        )

        self.run_sync("--id", "900", "--apply")

        self.assertEqual([], self.fake.mutations())

    def test_project_items_receive_file_order_without_changing_status(self):
        self.write_roadmap(
            roadmap_entry("900", "Planned Feature")
            + roadmap_entry("901", "Dependency Feature")
        )

        self.run_sync("--apply", skip_project=False)

        first_epic = self.find(roadmap_issues.roadmap_marker("900"))
        second_epic = self.find(roadmap_issues.roadmap_marker("901"))
        first_planning = [
            self.find(roadmap_issues.planning_marker("900", key))
            for key, _ in roadmap_issues.PLANNING
        ]
        phase1 = self.phase1()
        self.assertEqual("Planned", self.fake.project_items[phase1["number"]]["status"])
        self.assertIsNone(self.fake.project_items[phase1["number"]]["order"])
        self.assertEqual(1, self.fake.project_items[first_epic["number"]]["order"])
        self.assertEqual(2, self.fake.project_items[second_epic["number"]]["order"])
        self.assertIsNone(self.fake.project_items[first_epic["number"]]["status"])
        self.assertTrue(
            all(self.fake.project_items[issue["number"]]["order"] is None
                for issue in first_planning)
        )

    def test_sync_survives_github_auto_adding_sub_issues_to_the_board(self):
        self.fake.auto_add_sub_issues = True

        self.run_sync("--apply", skip_project=False)

        epic = self.find(roadmap_issues.roadmap_marker("900"))
        phase1 = self.phase1()
        planning = [
            self.find(roadmap_issues.planning_marker("900", key))
            for key, _ in roadmap_issues.PLANNING
        ]
        auto_added = [phase1, *planning]
        self.assertTrue(
            all(issue["number"] in self.fake.project_items for issue in auto_added)
        )
        self.assertEqual("Planned", self.fake.project_items[phase1["number"]]["status"])
        self.assertEqual(1, self.fake.project_items[epic["number"]]["order"])

    def test_sync_survives_auto_add_of_a_sub_issue_linked_under_an_epic_on_the_board(self):
        self.run_sync("--apply", skip_project=False)
        self.fake.auto_add_sub_issues = True
        old = self.phase1()
        # The provisional Phase 1 is lost, so a later sync creates a new one under the Epic.
        for table in (self.fake.issues, self.fake.parents, self.fake.project_items):
            table.pop(old["number"], None)
        self.fake.blockers.pop(old["number"], None)

        self.run_sync("--apply", skip_project=False)

        new = self.phase1()
        self.assertNotEqual(old["number"], new["number"])
        self.assertEqual("Planned", self.fake.project_items[new["number"]]["status"])

    def auto_added_first(self, hidden):
        """Create the issues, then put each one on the board as the board's auto-add would."""
        self.write_roadmap(roadmap_entry("900", "Planned Feature"))
        self.run_sync("--apply")
        epic = self.find(roadmap_issues.roadmap_marker("900"))
        planning = [
            self.find(roadmap_issues.planning_marker("900", key))
            for key, _ in roadmap_issues.PLANNING
        ]
        phase1 = self.phase1()
        issues = [epic, *planning, phase1]
        for issue in issues:
            self.fake.project_items[issue["number"]] = {
                "id": f"PVTI_{issue['number']}", "status": "Backlog", "order": None,
            }
            if hidden:
                self.fake.hidden_items.add(issue["number"])
        return epic, planning, phase1

    def assert_sync_set_order_and_status(self, epic, planning, phase1):
        items = self.fake.project_items
        self.assertEqual(1, items[epic["number"]]["order"])
        self.assertEqual("Planned", items[phase1["number"]]["status"])
        # Only the provisional Phase 1 is moved to Planned; the others keep the board's status.
        self.assertEqual("Backlog", items[epic["number"]]["status"])
        self.assertEqual(
            ["Backlog"] * len(planning), [items[issue["number"]]["status"] for issue in planning]
        )

    def test_sync_keeps_items_the_board_auto_added_first_when_visible(self):
        epic, planning, phase1 = self.auto_added_first(hidden=False)

        with patch.object(
            sync_roadmap_issues.project_board, "add_issue_to_project",
            wraps=sync_roadmap_issues.project_board.add_issue_to_project,
        ) as add:
            self.run_sync("--apply", skip_project=False)

        add.assert_not_called()  # a visible item is looked up first, never added again
        self.assert_sync_set_order_and_status(epic, planning, phase1)

    def test_sync_keeps_items_the_board_auto_added_first_when_the_add_is_refused(self):
        epic, planning, phase1 = self.auto_added_first(hidden=True)

        with patch.object(
            sync_roadmap_issues.project_board, "add_issue_to_project",
            wraps=sync_roadmap_issues.project_board.add_issue_to_project,
        ) as add:
            self.run_sync("--apply", skip_project=False)

        # Each add was attempted and refused; the item the board added first is kept.
        added = sorted(call.args[2] for call in add.call_args_list)
        self.assertEqual(
            sorted([epic["number"], *(i["number"] for i in planning), phase1["number"]]), added
        )
        self.assert_sync_set_order_and_status(epic, planning, phase1)

    def test_project_items_are_still_added_when_order_field_is_missing(self):
        self.write_roadmap(roadmap_entry("900", "Planned Feature"))
        self.fake.has_roadmap_order = False

        _, output = self.run_sync("--apply", skip_project=False)

        self.assertIn("has no 'Roadmap order' number field", output)
        self.assertTrue(self.fake.project_items)
        self.assertTrue(all(item["order"] is None for item in self.fake.project_items.values()))

    def merged_spec_plan_fixture(self, tasks_exist=False):
        self.write_roadmap(roadmap_entry("900", "Planned Feature"))
        self.run_sync("--id", "900", "--apply")
        spec_plan = self.find(roadmap_issues.planning_marker("900", "spec-plan"))
        phase1 = self.phase1()
        spec_plan.update(state="closed", state_reason="completed")
        if tasks_exist:
            feature = self.root / "specs/900-planned-feature"
            feature.mkdir(parents=True)
            (feature / "tasks.md").write_text("# Tasks: X\n", encoding="utf-8")
        return spec_plan, phase1

    def test_merging_spec_plan_clears_only_the_phase_1_blocker(self):
        spec_plan, phase1 = self.merged_spec_plan_fixture()
        self.fake.add_issue(999, "manual blocker")
        self.fake.blockers[phase1["number"]].add(999)
        epic = self.find(roadmap_issues.roadmap_marker("900"))
        self.fake.blockers[epic["number"]] = {999}

        self.run_sync("--id", "900", "--apply")

        self.assertEqual({999}, self.fake.blockers[phase1["number"]])
        self.assertEqual({999}, self.fake.blockers[epic["number"]])
        self.fake.calls.clear()

        self.run_sync("--id", "900", "--apply")

        self.assertEqual([], self.fake.mutations())
        self.assertNotIn(spec_plan["number"], self.fake.blockers[phase1["number"]])

    def test_blocker_is_not_readded_after_spec_plan_merge(self):
        _, phase1 = self.merged_spec_plan_fixture()
        self.run_sync("--id", "900", "--apply")
        self.assertEqual(set(), self.fake.blockers.get(phase1["number"], set()))

        self.run_sync("--id", "900", "--apply")

        self.assertEqual(set(), self.fake.blockers.get(phase1["number"], set()))

    def test_phase_1_is_left_to_the_task_sync_once_tasks_md_exists(self):
        _, phase1 = self.merged_spec_plan_fixture(tasks_exist=True)
        phase1.update(title="Phase 1: Generated", body=phase1["body"] + "\nfrom tasks.md")
        before = dict(phase1)
        self.fake.calls.clear()

        self.run_sync("--id", "900", "--apply", skip_project=False)

        self.assertEqual(before, self.fake.issues[phase1["number"]])
        self.assertNotIn(phase1["number"], self.fake.project_items)
        self.assertFalse(any(call[:3] == ("api", "-X", "PATCH")
                             and call[3].endswith(f"issues/{phase1['number']}")
                             for call in self.fake.mutations()))
        self.assertEqual(set(), self.fake.blockers[phase1["number"]])

    def test_deferred_entry_closes_and_later_reopens_provisional_phase_1(self):
        self.run_sync("--id", "900", "--apply")
        phase1 = self.phase1()
        self.write_roadmap(roadmap_entry("900", "Planned Feature", "deferred"))

        self.run_sync("--id", "900", "--apply")

        self.assertEqual(("closed", "not_planned"), (phase1["state"], phase1["state_reason"]))
        self.write_roadmap(roadmap_entry("900", "Planned Feature"))

        self.run_sync("--id", "900", "--apply")

        self.assertEqual("open", phase1["state"])
        self.assertNotIn(sync_task_issues.PHASE_PAUSED_MARKER, phase1["body"])

    def test_deferred_entry_reopens_all_materialized_phases(self):
        phase1, phase2 = self.materialized_phases()
        self.write_roadmap(roadmap_entry("900", "Planned Feature", "deferred"))

        self.run_sync("--id", "900", "--apply")

        for phase in (phase1, phase2):
            self.assertEqual(("closed", "not_planned"), (
                phase["state"], phase["state_reason"]
            ))
            self.assertIn(sync_task_issues.PHASE_PAUSED_MARKER, phase["body"])

        self.write_roadmap(roadmap_entry("900", "Planned Feature"))
        self.run_sync("--id", "900", "--apply")

        for phase in (phase1, phase2):
            self.assertEqual("open", phase["state"])
            self.assertNotIn(sync_task_issues.PHASE_PAUSED_MARKER, phase["body"])

    def test_deferred_entry_does_not_close_active_or_completed_phases(self):
        phase1, _ = self.materialized_phases()
        cases = {
            "In progress": lambda: self.fake.branches.append(
                f"{phase1['number']}-planned-feature-phase-1-setup"
            ),
            "In review": lambda: self.fake.add_pull_request(
                70, "Phase PR", body=f"Closes #{phase1['number']}"
            ),
            "Done": lambda: phase1.update(state="closed", state_reason="completed"),
        }
        for status, arrange in cases.items():
            with self.subTest(status=status):
                phase1["state"] = "open"
                phase1["state_reason"] = None
                self.fake.branches.clear()
                self.fake.pull_requests.clear()
                arrange()
                self.write_roadmap(roadmap_entry("900", "Planned Feature", "deferred"))
                self.fake.calls.clear()

                result, output = self.run_sync("--id", "900", "--apply")
                self.assertEqual(1, result)
                self.assertIn(f"phase-1 (#{phase1['number']}, {status})", output)
                self.assertIn("cannot be closed while Phase work is active", output)
                self.assertNotIn("was removed from ROADMAP.md", output)
                self.assertEqual([], self.fake.mutations())

    def test_blocked_removed_entry_does_not_stop_other_roadmap_entries(self):
        phase1, _ = self.materialized_phases()
        phase1.update(state="closed", state_reason="completed")
        self.write_roadmap(roadmap_entry("901", "Dependency Feature"))

        result, output = self.run_sync("--apply")

        self.assertEqual(1, result)
        self.assertIn("Roadmap sync left blocked entries unchanged: 900", output)
        self.assertEqual("open", self.fake.issues[1]["state"])
        self.find(roadmap_issues.roadmap_marker("901"))

        calls_before = len(self.fake.mutations())
        result, _ = self.run_sync("--apply")
        self.assertEqual(1, result)
        self.assertEqual(calls_before, len(self.fake.mutations()))

    def test_provisional_phase_1_content_is_deterministic_and_repaired(self):
        self.run_sync("--id", "900", "--apply")
        phase1 = self.phase1()
        phase1["title"] = "edited"

        self.run_sync("--id", "900", "--apply")

        self.assertEqual("900 · Phase 1: Kickoff — Planned Feature", phase1["title"])
        self.assertIn("speckit-tasks", phase1["body"])

    def test_project_phase_1_planned_status_is_not_overwritten(self):
        self.run_sync("--id", "900", "--apply", skip_project=False)
        phase1 = self.phase1()
        self.fake.project_items[phase1["number"]]["status"] = "In progress"
        self.fake.calls.clear()

        self.run_sync("--id", "900", "--apply", skip_project=False)

        self.assertEqual("In progress", self.fake.project_items[phase1["number"]]["status"])

    def test_removed_entry_closes_provisional_phase_1(self):
        self.run_sync("--id", "900", "--apply")
        phase1 = self.phase1()
        self.write_roadmap("")

        self.run_sync("--apply")

        self.assertEqual("not_planned", phase1["state_reason"])
        self.assertIn("abandoned", phase1["labels"])

    def test_removed_entry_without_epic_still_retires_orphaned_phases(self):
        self.run_sync("--id", "900", "--apply")
        provisional = self.phase1()
        materialized = self.fake.add_issue(
            50,
            sync_task_issues.phase_marker("specs/900-planned-feature", "phase-2")
            + "\n"
            + roadmap_issues.roadmap_phase_marker("900", "phase-2"),
            title="Phase 2: Delivery",
            label="Story",
        )
        for issue in list(self.fake.issues.values()):
            if roadmap_issues.roadmap_marker("900") in (issue["body"] or ""):
                del self.fake.issues[issue["number"]]
        self.write_roadmap("")

        self.run_sync("--apply")

        for phase in (provisional, materialized):
            self.assertEqual(("closed", "not_planned"), (phase["state"], phase["state_reason"]))
            self.assertIn("abandoned", phase["labels"])

    def test_removed_entry_without_epic_keeps_in_progress_phase_guard(self):
        self.run_sync("--id", "900", "--apply")
        provisional = self.phase1()
        for issue in list(self.fake.issues.values()):
            if roadmap_issues.roadmap_marker("900") in (issue["body"] or ""):
                del self.fake.issues[issue["number"]]
        self.fake.branches.append(f"{provisional['number']}-planned-feature-phase-1-setup")
        self.write_roadmap("")

        _, output = self.run_sync("--apply")

        self.assertEqual("open", provisional["state"])
        self.assertIn("[skip]", output)

    def orphan_phase_without_epic(self):
        self.run_sync("--id", "900", "--apply")
        provisional = self.phase1()
        for issue in list(self.fake.issues.values()):
            if roadmap_issues.roadmap_marker("900") in (issue["body"] or ""):
                del self.fake.issues[issue["number"]]
        self.write_roadmap("")
        return provisional

    def test_removed_entry_without_epic_keeps_done_phase_guard(self):
        provisional = self.orphan_phase_without_epic()
        provisional.update(state="closed", state_reason="completed")
        self.fake.calls.clear()

        result, output = self.run_sync("--apply")

        self.assertEqual(1, result)
        self.assertEqual(("closed", "completed"), (provisional["state"], provisional["state_reason"]))
        self.assertNotIn("abandoned", provisional["labels"])
        self.assertEqual([], self.fake.mutations())
        self.assert_removed_entry_resolution_message(output, provisional, "Done")

    def test_removed_entry_without_epic_keeps_in_review_phase_guard(self):
        provisional = self.orphan_phase_without_epic()
        self.fake.add_pull_request(70, "Phase PR", body=f"Closes #{provisional['number']}")
        self.fake.calls.clear()

        result, output = self.run_sync("--apply")

        self.assertEqual(1, result)
        self.assertEqual("open", provisional["state"])
        self.assertNotIn("abandoned", provisional["labels"])
        self.assertEqual([], self.fake.mutations())
        self.assert_removed_entry_resolution_message(output, provisional, "In review")

    def test_hand_retiring_a_blocking_phase_unblocks_the_removed_entry(self):
        provisional = self.orphan_phase_without_epic()
        provisional.update(state="closed", state_reason="completed")
        result, _ = self.run_sync("--apply")
        self.assertEqual(1, result)

        provisional["state_reason"] = "not_planned"
        result, output = self.run_sync("--apply")

        self.assertEqual(0, result)
        self.assertNotIn("[skip]", output)
        self.assertIn(sync_task_issues.PHASE_RETIRED_MARKER, provisional["body"])
        self.assertIn("abandoned", provisional["labels"])

    def assert_removed_entry_resolution_message(self, output, phase, status):
        self.assertIn(f"(#{phase['number']}, {status})", output)
        self.assertIn("was removed from ROADMAP.md", output)
        self.assertIn("restore the entry in ROADMAP.md", output)
        self.assertIn("close the Phase as not planned and label it abandoned", output)
        self.assertNotIn("reopen a completed Phase", output)
        reminder = "close or retarget its open pull request and delete its branch"
        if status == "Done":
            self.assertNotIn(reminder, output)
        else:
            self.assertIn(reminder, output)

    def test_removed_entry_does_not_touch_a_remaining_entry(self):
        self.write_roadmap(
            roadmap_entry("900", "Planned Feature") + roadmap_entry("901", "Dependency Feature")
        )
        self.run_sync("--apply")
        kept_phase1 = self.phase1("901", "dependency-feature")
        kept_phase2 = self.fake.add_issue(
            60,
            roadmap_issues.phase_marker("specs/901-dependency-feature", "phase-2")
            + "\n"
            + roadmap_issues.roadmap_phase_marker("901", "phase-2"),
            title="Phase 2: Delivery",
            label="Story",
        )
        kept_epic = self.find(roadmap_issues.roadmap_marker("901"))
        removed_phase1 = self.phase1()
        removed_phase2 = self.fake.add_issue(
            61,
            roadmap_issues.phase_marker("specs/900-planned-feature", "phase-2")
            + "\n"
            + roadmap_issues.roadmap_phase_marker("900", "phase-2"),
            title="Phase 2: Delivery",
            label="Story",
        )
        self.write_roadmap(roadmap_entry("901", "Dependency Feature"))
        self.fake.calls.clear()

        self.run_sync("--apply")

        for phase in (removed_phase1, removed_phase2):
            self.assertEqual(("closed", "not_planned"), (phase["state"], phase["state_reason"]))
            self.assertIn("abandoned", phase["labels"])
        for issue in (kept_epic, kept_phase1, kept_phase2):
            self.assertEqual("open", issue["state"])
            self.assertNotIn("abandoned", issue["labels"])
        kept_planning = self.find(roadmap_issues.planning_marker("901", "spec-plan"))
        kept_numbers = {
            str(issue["number"]) for issue in (kept_epic, kept_planning, kept_phase1, kept_phase2)
        }

        def targets_kept_issue(arg):
            route = re.search(r"/issues/(\d+)(?:/|$)", arg)
            return arg in kept_numbers or (route is not None and route.group(1) in kept_numbers)

        touched = [
            call
            for call in self.fake.mutations()
            if any(targets_kept_issue(arg) for arg in map(str, call))
        ]
        self.assertEqual([], touched)

    def test_unlabelled_copy_of_an_epic_marker_stops_sync_before_creating_issues(self):
        self.write_roadmap(roadmap_entry("900", "Planned Feature"))
        marker = roadmap_issues.roadmap_marker("900")
        self.fake.add_issue(1, marker, label="Epic")
        self.fake.add_issue(2, f"copied\n{marker}")
        self.fake.calls.clear()

        with self.assertRaisesRegex(SystemExit, "Multiple issues match roadmap epic 900"):
            self.run_sync("--id", "900", "--apply")

        self.assertEqual([], self.fake.mutations())

    def test_marker_copy_by_a_public_outsider_is_ignored_and_does_not_stop_the_sync(self):
        self.write_roadmap(roadmap_entry("900", "Planned Feature"))
        marker = roadmap_issues.roadmap_marker("900")
        self.fake.add_issue(
            1, f"copied\n{marker}", author="stranger", author_association="NONE"
        )

        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            self.run_sync("--id", "900", "--apply")

        self.assertIn("#1", out.getvalue())
        self.assertIn("stranger", out.getvalue())
        epics = [i for i in self.fake.issues.values() if marker in i["body"] and i["number"] != 1]
        self.assertEqual(1, len(epics))

    def test_marker_by_a_bot_or_a_collaborator_still_counts(self):
        marker = roadmap_issues.roadmap_marker("900")
        for author, association in (("github-actions[bot]", "NONE"), ("dev", "COLLABORATOR")):
            issue = {"number": 1, "body": marker, "author": author,
                     "author_association": association}
            epic, _ = roadmap_issues.index_roadmap_issues([issue], "900")
            self.assertEqual(1, epic["number"], author)

    def test_a_maintainer_only_label_makes_an_issue_trusted(self):
        marker = roadmap_issues.roadmap_marker("900")
        for label in ("Epic", "Story", "Planning"):
            issue = {"number": 1, "body": marker, "author": "departed-user",
                     "author_association": "NONE", "labels": [label]}
            epic, _ = roadmap_issues.index_roadmap_issues([issue], "900")
            self.assertEqual(1, epic["number"], label)
        unlabelled = {"number": 1, "body": marker, "author": "departed-user",
                      "author_association": "NONE", "labels": ["bug"]}
        epic, _ = roadmap_issues.index_roadmap_issues([unlabelled], "900")
        self.assertIsNone(epic)

    def test_a_labelled_epic_by_a_departed_author_is_not_duplicated(self):
        self.write_roadmap(roadmap_entry("900", "Planned Feature"))
        marker = roadmap_issues.roadmap_marker("900")
        self.fake.add_issue(
            1, marker, label="Epic", author="ghost", author_association="CONTRIBUTOR"
        )

        self.run_sync("--id", "900", "--apply")

        epics = [i for i in self.fake.issues.values() if marker in i["body"]]
        self.assertEqual([1], [i["number"] for i in epics])

    def test_an_outsider_marker_issue_of_a_removed_entry_is_never_touched(self):
        self.write_roadmap("")
        marker = roadmap_issues.roadmap_marker("900")
        self.fake.add_issue(
            1, f"copied\n{marker}", author="stranger", author_association="NONE"
        )
        self.fake.add_issue(
            2,
            f"copied\n{roadmap_issues.planning_marker('900', 'spec-plan')}",
            author="stranger",
            author_association="NONE",
        )
        self.fake.add_issue(
            3,
            f"copied\n{roadmap_issues.roadmap_phase_marker('900', 'phase-1')}",
            author="stranger",
            author_association="NONE",
        )
        self.fake.calls.clear()

        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.run_sync("--apply")

        self.assertEqual([], self.fake.mutations())
        for number in (1, 2, 3):
            self.assertEqual("open", self.fake.issues[number]["state"])
            self.assertNotIn("abandoned", self.fake.issues[number]["labels"])

    def test_an_outsider_marker_issue_is_not_a_roadmap_entry_for_dependencies(self):
        marker = roadmap_issues.roadmap_marker("950")
        self.fake.add_issue(
            1, f"copied\n{marker}", author="stranger", author_association="NONE"
        )
        self.fake.add_issue(
            2, "x", author="stranger", author_association="NONE"
        )
        self.fake.calls.clear()

        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.run_sync("--apply")

        touched = [
            call for call in self.fake.mutations() if any("/issues/1" in str(a) or a == 1 for a in call)
        ]
        self.assertEqual([], touched)

    def test_an_outsider_issue_is_warned_about_once_per_run(self):
        outsider = {"number": 7, "body": roadmap_issues.roadmap_marker("900"), "author": "stranger",
                    "author_association": "NONE", "labels": []}
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            for _ in range(3):
                roadmap_issues.trusted_issues([outsider])

        self.assertEqual(1, err.getvalue().count("#7"))

    def test_only_trusted_issues_add_roadmap_ids(self):
        marker = roadmap_issues.roadmap_marker("950")
        outsider = {"number": 1, "body": marker, "author": "stranger",
                    "author_association": "NONE", "labels": []}
        labelled = {"number": 2, "body": roadmap_issues.roadmap_marker("951"), "author": "ghost",
                    "author_association": "NONE", "labels": ["Epic"]}
        member = {"number": 3, "body": roadmap_issues.roadmap_marker("952"), "author": "dev",
                  "author_association": "MEMBER", "labels": []}

        with contextlib.redirect_stderr(io.StringIO()):
            ids = sync_roadmap_issues.marker_roadmap_ids([outsider, labelled, member])

        self.assertEqual({"951", "952"}, ids)

    def test_find_phase1_ignores_an_outsider_stable_marker(self):
        marker = roadmap_issues.roadmap_phase_marker("900", "phase-1")
        outsider = {"number": 7, "body": marker, "author": "stranger",
                    "author_association": "NONE", "labels": []}
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertIsNone(
                sync_roadmap_issues.find_phase1([outsider], "specs/900-planned-feature")
            )

    def test_find_phase1_keeps_a_labelled_issue_of_a_departed_author(self):
        marker = roadmap_issues.roadmap_phase_marker("900", "phase-1")
        issue = {"number": 7, "body": marker, "author": "ghost",
                 "author_association": "NONE", "labels": ["Story"]}

        found = sync_roadmap_issues.find_phase1([issue], "specs/900-planned-feature")

        self.assertEqual(7, found["number"])

    def test_rate_limit_response_is_retried_with_backoff(self):
        from subprocess import CompletedProcess

        responses = [
            CompletedProcess(["gh"], 1, "", "HTTP 429: secondary rate limit"),
            CompletedProcess(["gh"], 0, "ok", ""),
        ]
        stderr = io.StringIO()
        with patch.object(sync_task_issues.subprocess, "run", side_effect=responses) as run, \
             patch.object(sync_task_issues.time, "sleep") as sleep, \
             contextlib.redirect_stderr(stderr):
            result = sync_task_issues.gh("api", "repos/o/r/issues")

        self.assertEqual("ok", result.stdout)
        self.assertEqual(2, run.call_count)
        sleep.assert_called_once_with(60)
        self.assertIn("retrying in 60s", stderr.getvalue())

    def test_permission_403_is_not_retried(self):
        from subprocess import CompletedProcess

        response = CompletedProcess(
            ["gh"], 1, "", "HTTP 403: Resource not accessible by integration"
        )
        with patch.object(sync_task_issues.subprocess, "run", return_value=response) as run:
            result = sync_task_issues.gh("api", "repos/o/r/issues", check=False)

        self.assertEqual(1, run.call_count)
        self.assertEqual(1, result.returncode)


WRAPPED_ENTRY = """### 910 — Wrapped Feature  [status: planned]

- **Description:** First part of the description
  that wraps onto a second line
    and a third line.
- **Outcome:** Short outcome.
- **Scope (in):** Included work
  continues here.

  A blank line is skipped.
- **Depends on:** none
- **Spec dir:** `specs/910-wrapped-feature/`
- **Notes:** Note start
  note end.
"""


class WrappedFieldTest(unittest.TestCase):
    def parse(self):
        return roadmap_issues.parse_roadmap(SECTION + WRAPPED_ENTRY)["910"]

    def test_indented_continuation_lines_join_with_single_spaces(self):
        fields = self.parse()["fields"]
        self.assertEqual(
            "First part of the description that wraps onto a second line and a third line.",
            fields["Description"],
        )
        self.assertEqual("Included work continues here. A blank line is skipped.", fields["Scope (in)"])
        self.assertEqual("Note start note end.", fields["Notes"])

    def test_following_fields_still_parse(self):
        entry = self.parse()
        self.assertEqual("none", entry["fields"]["Depends on"])
        self.assertEqual("specs/910-wrapped-feature", entry["spec_dir"])
        self.assertEqual("Short outcome.", entry["fields"]["Outcome"])

    def test_heading_ends_a_field_and_stray_text_is_ignored(self):
        text = WRAPPED_ENTRY + "\n## Other\n  stray indented text\n"
        fields = roadmap_issues.parse_roadmap(SECTION + text)["910"]["fields"]
        self.assertEqual("Note start note end.", fields["Notes"])

    def test_fenced_code_is_dropped_from_a_field(self):
        text = (
            SECTION + "### 910 — T  [status: planned]\n\n- **Description:** D.\n"
            "- **Depends on:** none\n- **Notes:** Before.\n  ```sh\n  run this\n  ```\n  After.\n"
        )
        entry = roadmap_issues.parse_roadmap(text)["910"]
        self.assertEqual("Before. After.", entry["fields"]["Notes"])
        self.assertNotIn("```", roadmap_issues.roadmap_epic_body(entry, {}))

    def test_epic_body_has_wrapped_text_and_notes_after_governed_by(self):
        text = WRAPPED_ENTRY.replace(
            "- **Spec dir:**", "- **Governed by:** the constitution\n- **Spec dir:**"
        )
        entry = roadmap_issues.parse_roadmap(SECTION + text)["910"]
        body = roadmap_issues.roadmap_epic_body(entry, {})
        self.assertIn("that wraps onto a second line and a third line.", body)
        self.assertIn("- **Notes:** Note start note end.", body)
        self.assertLess(body.index("**Governed by:**"), body.index("**Notes:**"))

    def test_epic_body_notes_follow_depends_on_when_no_governed_by(self):
        entry = self.parse()
        body = roadmap_issues.roadmap_epic_body(entry, {})
        self.assertLess(body.index("**Depends on:**"), body.index("**Notes:**"))


def two_entries(notes):
    def entry(number, extra=""):
        return (
            f"### {number} — T{number}  [status: planned]\n\n- **Description:** D.\n"
            f"- **Outcome:** O.\n- **Scope (in):** S.\n- **Depends on:** none\n{extra}\n"
        )

    return entry("910", notes) + entry("911")


class ParserAgreementTest(unittest.TestCase):
    FIXTURES = {
        "wrapped entry": (WRAPPED_ENTRY, {"Description": "First part of the description that wraps onto a second line and a third line."}),
        "notes with two paragraphs": (
            "### 910 — T  [status: planned]\n\n- **Description:** D.\n- **Outcome:** O.\n- **Scope (in):** S.\n- **Depends on:** none\n"
            "- **Notes:** First paragraph.\n\n  Second paragraph.\n",
            {},
        ),
        "fenced block in notes": (
            "### 910 — T  [status: planned]\n\n- **Description:** D.\n- **Outcome:** O.\n- **Scope (in):** S.\n- **Depends on:** none\n"
            "- **Notes:** Before code.\n  ```sh\n  run this\n  ```\n  After code.\n",
            {},
        ),
        "inline triple-backtick span in notes": (
            two_entries("- **Notes:** see\n  ```x```\n  more.\n"), {}),
        "four-backtick fence holding a three-backtick line": (
            two_entries("- **Notes:** a\n  ````\n  ```\n  inner\n  ````\n  b\n"), {}),
        "tilde fence": (two_entries("- **Notes:** a\n  ~~~\n  code\n  ~~~\n  b\n"), {}),
        "level 4 heading ends the entry": (
            two_entries("- **Notes:** a\n#### Sub\nprose after\n"), {}),
        "lazy continuation in notes": (
            "### 910 — T  [status: planned]\n\n- **Description:** D.\n- **Outcome:** O.\n- **Scope (in):** S.\n- **Depends on:** none\n"
            "- **Notes:** Start of note\nlazy end of note.\n",
            {},
        ),
        "lazy continuation in description": (
            "### 910 — T  [status: planned]\n\n- **Description:** Start of description\nlazy end of it.\n"
            "- **Outcome:** O.\n- **Scope (in):** S.\n- **Depends on:** none\n- **Notes:** N.\n",
            {"Description": "Start of description lazy end of it."},
        ),
    }

    def test_sync_parser_matches_the_validator_on_continuations(self):
        for name, (body, expected_fields) in self.FIXTURES.items():
            with self.subTest(name):
                text = "# Roadmap\n\n## Planned Specs\n\n" + body
                check_roadmap.validate_roadmap_text(text)
                entries = {}
                check_roadmap_dependencies.parse_roadmap(text, entries)
                synced = roadmap_issues.parse_roadmap(text)["910"]["fields"]
                self.assertEqual(list(entries), list(roadmap_issues.parse_roadmap(text)))
                self.assertEqual(
                    " ".join(entries["910"]["notes"].split()),
                    " ".join(synced["Notes"].split()),
                )
                for field, value in expected_fields.items():
                    self.assertEqual(value, synced[field])
                self.assertEqual("none", synced["Depends on"])


CHARACTERIZATION_ROADMAP = """# Roadmap

## Planned Specs

<!-- a comment
spanning lines -->
### 910 — First  [status: planned]

- **Description:** One <!-- inline --> two
  three.
- **Outcome:** O.
- **Scope (in):** S.
- **Scope (out):** Nothing.
- **Depends on:** none
- **Governed by:** the constitution
- **Spec dir:** `specs/910-custom/`
- **Notes:** Start.

  ```sh
  hidden
  ```
  End `code`.

### 911 — Second  [status: deferred]

- **Description:** D.
- **Outcome:** O.
- **Scope (in):** S.
- **Depends on:** 910
"""


class SyncParserCharacterizationTest(unittest.TestCase):
    def test_fixture_entries_are_exactly_these(self):
        entries = roadmap_issues.parse_roadmap(CHARACTERIZATION_ROADMAP)
        self.assertEqual(["910", "911"], list(entries))
        first = entries["910"]
        self.assertEqual(("First", "planned", "specs/910-custom"),
                         (first["title"], first["status"], first["spec_dir"]))
        self.assertEqual(
            {
                "Description": "One two three.",
                "Outcome": "O.",
                "Scope (in)": "S.",
                "Scope (out)": "Nothing.",
                "Depends on": "none",
                "Governed by": "the constitution",
                "Spec dir": "`specs/910-custom/`",
                "Notes": "Start. End `code`.",
            },
            {k: " ".join(v.split()) for k, v in first["fields"].items()},
        )
        second = entries["911"]
        self.assertEqual("deferred", second["status"])
        self.assertIsNone(second["spec_dir"])
        self.assertEqual("910", second["fields"]["Depends on"])

    @unittest.skipUnless(
        (Path(__file__).resolve().parent.parent / "ROADMAP.md").is_file(),
        "no ROADMAP.md yet (an uninitialized repository, such as the template)",
    )
    def test_real_roadmap_matches_the_validator(self):
        text = (Path(__file__).resolve().parent.parent / "ROADMAP.md").read_text(encoding="utf-8")
        validated = {}
        check_roadmap_dependencies.parse_roadmap(text, validated, statuses=roadmap_issues.PLAN_STATUSES)
        synced = roadmap_issues.parse_roadmap(text)
        self.assertEqual(list(validated), list(synced))
        for number, entry in synced.items():
            self.assertEqual(validated[number]["title"], entry["title"])
            self.assertEqual(validated[number]["status"], entry["status"])
            self.assertEqual(validated[number]["depends"] or ["none"],
                             [d.strip() for d in entry["fields"]["Depends on"].split(",")])
            self.assertEqual(" ".join(validated[number]["notes"].split()),
                             " ".join(entry["fields"].get("Notes", "").split()))

    def test_duplicate_roadmap_id_is_rejected(self):
        text = "# R\n\n## Planned Specs\n\n" + "### 910 — T  [status: planned]\n\n- **Depends on:** none\n" * 2
        with self.assertRaises(SystemExit) as raised:
            roadmap_issues.parse_roadmap(text)
        self.assertIn("910", str(raised.exception))


class SyncReadsExactlyWhatTheValidatorAcceptsTest(unittest.TestCase):
    SHAPES = {
        "intro paragraph and thematic break": (
            "# Roadmap\n\nIntro text.\n---\n\n## Planned Specs\n\n" + ENTRY_910
        ),
        "Setext title": "Roadmap\n=======\n\n## Planned Specs\n\n" + ENTRY_910,
        "thematic break under a later section": (
            "# Roadmap\n\n## Planned Specs\n\n" + ENTRY_910 + "\n## Notes\n\nText.\n---\n"
        ),
        "hashtag line without a space": (
            "# Roadmap\n\n#tag line\n\n## Planned Specs\n\n" + ENTRY_910 + "\n## Notes\n\n#another tag\n"
        ),
    }

    def test_validator_and_sync_agree_on_the_entries(self):
        for name, text in self.SHAPES.items():
            with self.subTest(name):
                check_roadmap.validate_roadmap_text(text)
                synced = roadmap_issues.parse_roadmap(text)
                self.assertEqual(["910"], list(synced))
                self.assertEqual("N.", synced["910"]["fields"]["Notes"])

    def test_entry_outside_planned_specs_exits(self):
        text = SECTION + ENTRY_910 + "\n## Archive\n\n" + ENTRY_910.replace("910", "911")
        with self.assertRaises(SystemExit) as raised:
            roadmap_issues.parse_roadmap(text)
        self.assertIn("outside Planned Specs", str(raised.exception))

    def test_stricter_field_regex_needs_a_space_after_the_colon(self):
        text = SECTION + ENTRY_910.replace("- **Notes:** N.", "- **Notes:**text")
        fields = roadmap_issues.parse_roadmap(text)["910"]["fields"]
        self.assertNotIn("Notes", fields)
        self.assertEqual("none - **Notes:**text", fields["Depends on"])


class UninitializedRepositoryTest(unittest.TestCase):
    def run_main(self, *directories):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "scripts").mkdir(exist_ok=True)
            (root / "scripts" / "project_context.py").write_text("", encoding="utf-8")
            for name in directories:
                (root / name).mkdir(parents=True)
            output = io.StringIO()
            with (
                patch.object(sync_task_issues, "ROOT", root),
                patch.object(sync_task_issues, "origin_repo", side_effect=AssertionError("no GitHub access")),
                contextlib.redirect_stdout(output),
                contextlib.redirect_stderr(io.StringIO()) as errors,
            ):
                try:
                    code = sync_roadmap_issues.main(["--skip-project"])
                except SystemExit as error:
                    code = error.code
        return code, output.getvalue(), errors.getvalue()

    def test_an_uninitialized_repository_passes_with_one_clear_line(self):
        code, output, _ = self.run_main()
        self.assertEqual(code, 0)
        self.assertEqual(output, "Not initialized yet: no ROADMAP.md. See docs/bootstrap.md.\n")

    def test_an_initialized_repository_without_a_roadmap_fails_clearly(self):
        code, _, _ = self.run_main("specs/001-x")
        self.assertIn("ROADMAP.md is missing", str(code))
        self.assertIn("docs/bootstrap.md", str(code))

    def test_a_mistyped_root_is_an_error_not_uninitialized(self):
        with tempfile.TemporaryDirectory() as directory:
            output = io.StringIO()
            with (
                patch.object(sync_task_issues, "ROOT", Path(directory) / "typo"),
                contextlib.redirect_stdout(output),
                self.assertRaises(SystemExit) as raised,
            ):
                sync_roadmap_issues.main(["--skip-project"])
        self.assertIn("not a repository root", str(raised.exception.code))
        self.assertEqual(output.getvalue(), "")


class DryRunOrderTest(unittest.TestCase):
    """The dry run's stdout feeds the digest of `bootstrap.py start`, which a later process
    recomputes: it must not depend on per-process hash randomisation (set iteration order)."""

    PROGRAM = """
import importlib.util, sys
sys.path.insert(0, sys.argv[1])
import project_board
spec = importlib.util.spec_from_file_location("sync_roadmap_issues", sys.argv[2])
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
ids = ["%03d" % number for number in range(1, 9)]
entries = {i: {"id": i, "status": "planned",
               "fields": {"Depends on": " ".join(d for d in ids if d != i)}} for i in ids}
module.sync_dependencies("repos/o/r", set(ids), entries, {}, False)
"""

    def stdout_under(self, seed):
        result = subprocess.run(
            [sys.executable, "-c", self.PROGRAM, str(SCRIPT_PATH.parent), str(SCRIPT_PATH)],
            env={**os.environ, "PYTHONHASHSEED": str(seed)},
            capture_output=True, text=True, check=True)
        return result.stdout

    def test_the_dependency_lines_are_the_same_under_every_hash_seed(self):
        outputs = {self.stdout_under(seed) for seed in range(1, 7)}

        self.assertEqual(1, len(outputs), "the output order depends on the hash seed")
        self.assertIn("[dry-run] make new epic for 001 blocked by new epic for 002",
                      outputs.pop())


if __name__ == "__main__":
    unittest.main()
