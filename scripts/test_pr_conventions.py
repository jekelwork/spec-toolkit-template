import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from scripts import pr_conventions

SCRIPT = Path(__file__).with_name("pr_conventions.py")


class PrConventionsTest(unittest.TestCase):
    def test_rejects_legacy_task_branch_work_id(self):
        with self.assertRaises(pr_conventions.ConventionError):
            pr_conventions.parse_branch("22-t060-hold-security-review")

    def test_three_digit_task_branch_is_only_a_spec_branch(self):
        # "123-t001-foo" is no longer an issue branch; it parses as a Spec Kit
        # branch and is rejected unless it changes files under specs/123-*/.
        metadata = pr_conventions.parse_branch("123-t001-foo")

        self.assertEqual("spec", metadata.branch_type)
        with self.assertRaisesRegex(pr_conventions.ConventionError, "must change a file"):
            pr_conventions.validate_spec_branch_changes(metadata, ["src/app.py"])

    def test_parses_non_spec_maintenance_branch(self):
        metadata = pr_conventions.parse_branch(
            "107-chore-enforce-issue-backed-branches"
        )

        self.assertEqual("issue", metadata.branch_type)
        self.assertEqual("chore", metadata.work_id)

    def test_parses_spec_kit_generated_branch(self):
        metadata = pr_conventions.parse_branch("002-example-pipeline")

        self.assertEqual("spec", metadata.branch_type)
        self.assertEqual(2, metadata.feature_number)
        self.assertEqual("example-pipeline", metadata.slug)

    def test_parses_zero_padded_spec_feature_branch(self):
        metadata = pr_conventions.parse_branch("005-example-workspace")

        self.assertEqual("spec", metadata.branch_type)
        self.assertEqual(5, metadata.feature_number)
        self.assertEqual("005", metadata.feature_id)

    def test_parses_unpadded_spec_feature_branch_at_100(self):
        metadata = pr_conventions.parse_branch("100-roadmap-improvements")

        self.assertEqual("spec", metadata.branch_type)
        self.assertEqual(100, metadata.feature_number)
        self.assertEqual("100", metadata.feature_id)

    def test_spec_branch_rejects_changes_outside_its_numbered_directory(self):
        metadata = pr_conventions.parse_branch("422-feat-accept-ids")

        with self.assertRaisesRegex(
            pr_conventions.ConventionError, "must change a file under"
        ):
            pr_conventions.validate_spec_branch_changes(
                metadata,
                ["README.md", "specs/004-example-state/spec.md"],
            )

    def test_spec_branch_rejects_file_without_a_directory(self):
        metadata = pr_conventions.parse_branch("100-roadmap-improvements")

        with self.assertRaisesRegex(
            pr_conventions.ConventionError, "must change a file under"
        ):
            pr_conventions.validate_spec_branch_changes(
                metadata, ["specs/100-roadmap-improvements"]
            )

    def test_spec_branch_rejects_path_with_parent_directory_segment(self):
        metadata = pr_conventions.parse_branch("100-roadmap-improvements")

        with self.assertRaisesRegex(
            pr_conventions.ConventionError, "must change a file under"
        ):
            pr_conventions.validate_spec_branch_changes(
                metadata, ["specs/../specs/100-roadmap-improvements/spec.md"]
            )

    def test_spec_branch_accepts_changes_in_its_numbered_directory(self):
        metadata = pr_conventions.parse_branch("100-roadmap-improvements")

        pr_conventions.validate_spec_branch_changes(
            metadata, ["specs/100-roadmap-improvements/spec.md"]
        )

    def test_spec_branch_accepts_zero_padded_directory(self):
        metadata = pr_conventions.parse_branch("005-example-workspace")

        pr_conventions.validate_spec_branch_changes(
            metadata, ["specs/005-example-workspace/spec.md"]
        )

    def test_spec_branch_preserves_over_padded_feature_id(self):
        metadata = pr_conventions.parse_branch("0005-example-workspace")

        pr_conventions.validate_spec_branch_changes(
            metadata, ["specs/0005-example-workspace/spec.md"]
        )
        with self.assertRaises(pr_conventions.ConventionError):
            pr_conventions.validate_spec_branch_changes(
                metadata, ["specs/005-example-workspace/spec.md"]
            )

    def test_rejects_spec_branch_with_fewer_than_three_digits(self):
        with self.assertRaises(pr_conventions.ConventionError):
            pr_conventions.parse_branch("07-enforce-branches")

    def test_parses_phase_issue_branch(self):
        metadata = pr_conventions.parse_branch(
            "81-phase-2-foundational-blocking-prerequisites"
        )

        self.assertEqual("phase", metadata.branch_type)
        self.assertEqual(81, metadata.issue_number)
        self.assertEqual(2, metadata.phase_number)
        self.assertEqual("foundational-blocking-prerequisites", metadata.slug)

    def test_parses_github_suggested_phase_branch(self):
        metadata = pr_conventions.parse_branch(
            "82-first-feature---phase-3-user-story-1---"
            "sign-up-for-an-account-priority-p1-mvp"
        )

        self.assertEqual("phase", metadata.branch_type)
        self.assertEqual(82, metadata.issue_number)
        self.assertEqual(3, metadata.phase_number)
        self.assertEqual(
            "user-story-1---sign-up-for-an-account-priority-p1-mvp",
            metadata.slug,
        )

    def test_rejects_branch_without_numeric_issue_prefix(self):
        with self.assertRaisesRegex(
            pr_conventions.ConventionError, "Branch must match"
        ):
            pr_conventions.parse_branch("feature-add-sign-in")

    def test_rejects_branch_with_unrecognised_work_id(self):
        with self.assertRaises(pr_conventions.ConventionError):
            pr_conventions.parse_branch("22-task-hold-security-review")

    def test_rejects_non_kebab_case_slug(self):
        with self.assertRaises(pr_conventions.ConventionError):
            pr_conventions.parse_branch("22-chore-Hold_Security_Review")

    def test_validates_issue_title_and_state(self):
        metadata = pr_conventions.parse_branch("22-chore-hold-security-review")

        pr_conventions.validate_issue(
            metadata, "CHORE: Hold the design-level security review", "OPEN"
        )

    def test_accepts_maintenance_issue_prefix_regardless_of_case(self):
        for work_id in ("chore", "ci", "docs", "fix", "refactor", "spec", "test"):
            metadata = pr_conventions.parse_branch(f"107-{work_id}-update-tooling")
            for prefix in (work_id, work_id.upper(), work_id.capitalize()):
                with self.subTest(work_id=work_id, prefix=prefix):
                    pr_conventions.validate_issue(
                        metadata, f"{prefix}: Update tooling", "OPEN"
                    )

    def test_rejects_mismatched_or_malformed_maintenance_issue_prefix(self):
        metadata = pr_conventions.parse_branch("107-chore-update-tooling")
        for title in ("fix: Update tooling", "chore Update tooling", "chore:", "chore: "):
            with self.subTest(title=title):
                with self.assertRaises(pr_conventions.ConventionError):
                    pr_conventions.validate_issue(metadata, title, "OPEN")

    def test_validates_uppercase_maintenance_issue_prefix(self):
        metadata = pr_conventions.parse_branch(
            "107-chore-enforce-issue-backed-branches"
        )

        pr_conventions.validate_issue(
            metadata,
            "CHORE: Enforce issue-backed branches",
            "OPEN",
        )

    def test_validates_phase_issue_title(self):
        metadata = pr_conventions.parse_branch(
            "81-phase-2-foundational-blocking-prerequisites"
        )

        pr_conventions.validate_issue(
            metadata,
            "User Sign-In - Phase 2: Foundational (Blocking Prerequisites)",
            "OPEN",
        )

    def test_validates_github_suggested_phase_branch_title(self):
        metadata = pr_conventions.parse_branch(
            "82-first-feature---phase-3-user-story-1---"
            "sign-up-for-an-account-priority-p1-mvp"
        )

        pr_conventions.validate_issue(
            metadata,
            "User Sign-In - Phase 3: User Story 1 - Sign up for an account "
            "(Priority: P1) 🎯 MVP",
            "OPEN",
        )

    def test_rejects_mismatched_phase_issue_title(self):
        metadata = pr_conventions.parse_branch("81-phase-2-foundational-prerequisites")

        with self.assertRaisesRegex(
            pr_conventions.ConventionError, "must contain 'Phase 2:'"
        ):
            pr_conventions.validate_issue(
                metadata,
                "User Sign-In - Phase 3: Foundational",
                "OPEN",
            )

    def test_rejects_closed_issue(self):
        metadata = pr_conventions.parse_branch("22-chore-hold-security-review")

        with self.assertRaisesRegex(pr_conventions.ConventionError, "must be open"):
            pr_conventions.validate_issue(
                metadata,
                "CHORE: Hold the design-level security review",
                "CLOSED",
            )

    def test_appends_closing_reference(self):
        body, changed = pr_conventions.ensure_closing_reference(
            "## Summary\n\nAdds validation.\n", 107
        )

        self.assertTrue(changed)
        self.assertEqual(
            "## Summary\n\nAdds validation.\n\nCloses #107\n",
            body,
        )

    def test_does_not_duplicate_supported_closing_reference(self):
        original = "## Summary\n\nResolves #107\n"

        body, changed = pr_conventions.ensure_closing_reference(original, 107)

        self.assertFalse(changed)
        self.assertEqual(original, body)

    def test_does_not_duplicate_github_closing_keywords(self):
        for keyword in (
            "close",
            "closes",
            "closed",
            "fix",
            "fixes",
            "fixed",
            "resolve",
            "resolves",
            "resolved",
        ):
            with self.subTest(keyword=keyword):
                original = f"{keyword.title()} #107\n"

                body, changed = pr_conventions.ensure_closing_reference(
                    original, 107
                )

                self.assertFalse(changed)
                self.assertEqual(original, body)

    def test_does_not_duplicate_colon_style_closing_reference(self):
        original = "Closes: #107\n"

        body, changed = pr_conventions.ensure_closing_reference(original, 107)

        self.assertFalse(changed)
        self.assertEqual(original, body)

    def test_does_not_duplicate_same_repository_closing_reference(self):
        original = "Closes example-org/repository#107\n"

        body, changed = pr_conventions.ensure_closing_reference(
            original, 107, "example-org/repository"
        )

        self.assertFalse(changed)
        self.assertEqual(original, body)

    def test_ignores_closing_reference_to_another_repository(self):
        body, changed = pr_conventions.ensure_closing_reference(
            "Closes another/repository#107", 107
        )

        self.assertTrue(changed)
        self.assertEqual(
            "Closes another/repository#107\n\nCloses #107\n",
            body,
        )

    def test_does_not_confuse_issue_number_prefixes(self):
        body, changed = pr_conventions.ensure_closing_reference("Closes #1070", 107)

        self.assertTrue(changed)
        self.assertEqual("Closes #1070\n\nCloses #107\n", body)


SHA = "a" * 40
ZERO_SHA = "0" * 40


class CheckPushedBranchesTest(unittest.TestCase):
    def test_accepts_valid_pushed_branches(self):
        errors = pr_conventions.check_pushed_branches(
            [
                f"refs/heads/x {SHA} refs/heads/107-chore-enforce-branches {ZERO_SHA}",
                f"refs/heads/y {SHA} refs/heads/002-example-pipeline {SHA}",
                f"refs/heads/z {SHA} refs/heads/81-phase-2-foundational-setup {SHA}",
            ]
        )

        self.assertEqual([], errors)

    def test_rejects_invalid_remote_branch_name(self):
        errors = pr_conventions.check_pushed_branches(
            [f"refs/heads/my-feature {SHA} refs/heads/my-feature {ZERO_SHA}\n"]
        )

        self.assertEqual(1, len(errors))
        self.assertIn("'my-feature'", errors[0])

    def test_checks_remote_name_not_local_name(self):
        errors = pr_conventions.check_pushed_branches(
            [f"refs/heads/107-chore-ok {SHA} refs/heads/wip {ZERO_SHA}"]
        )

        self.assertEqual(1, len(errors))
        self.assertIn("'wip'", errors[0])

    def test_skips_deletions_tags_main_and_blank_lines(self):
        errors = pr_conventions.check_pushed_branches(
            [
                f"(delete) {ZERO_SHA} refs/heads/old-branch {SHA}",
                f"refs/tags/v1 {SHA} refs/tags/v1 {ZERO_SHA}",
                f"refs/heads/main {SHA} refs/heads/main {SHA}",
                "",
            ]
        )

        self.assertEqual([], errors)

    def test_remote_name_decides_main_exemption(self):
        errors = pr_conventions.check_pushed_branches(
            [f"refs/heads/main {SHA} refs/heads/wip {ZERO_SHA}"]
        )

        self.assertEqual(1, len(errors))
        self.assertIn("'wip'", errors[0])

        self.assertEqual(
            [],
            pr_conventions.check_pushed_branches(
                [f"refs/heads/wip {SHA} refs/heads/main {SHA}"]
            ),
        )

    def test_rejects_malformed_line(self):
        with self.assertRaises(pr_conventions.ConventionError):
            pr_conventions.check_pushed_branches(["refs/heads/x"])


class CheckPushCommandTest(unittest.TestCase):
    def run_check_push(self, stdin: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, str(SCRIPT), "check-push"],
            input=stdin,
            capture_output=True,
            text=True,
            check=False,
        )

    def test_exits_non_zero_and_names_invalid_branch(self):
        result = self.run_check_push(
            f"refs/heads/x {SHA} refs/heads/my-feature {ZERO_SHA}\n"
        )

        self.assertNotEqual(0, result.returncode)
        self.assertIn("'my-feature'", result.stderr)

    def test_exits_zero_for_valid_or_empty_input(self):
        valid = f"refs/heads/x {SHA} refs/heads/107-chore-ok {ZERO_SHA}\n"

        self.assertEqual(0, self.run_check_push(valid).returncode)
        self.assertEqual(0, self.run_check_push("").returncode)


class ValidateSpecBranchCommandTest(unittest.TestCase):
    def run_branch_command(
        self, command: str, branch: str, changed_paths: list[str]
    ) -> subprocess.CompletedProcess:
        with tempfile.TemporaryDirectory() as directory:
            changed_paths_file = Path(directory) / "changed-paths.txt"
            changed_paths_file.write_text(
                "\n".join(changed_paths), encoding="utf-8"
            )
            return subprocess.run(
                [
                    sys.executable,
                    str(SCRIPT),
                    command,
                    branch,
                    "--changed-paths-file",
                    str(changed_paths_file),
                ],
                capture_output=True,
                text=True,
                check=False,
            )

    def test_matching_spec_directory_disambiguates_issue_like_spec_slug(self):
        result = self.run_branch_command(
            "parse-pr-branch",
            "100-spec-create-feature",
            ["specs/100-create-feature/spec.md"],
        )

        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual("spec", json.loads(result.stdout)["branch_type"])

    def test_matching_spec_directory_disambiguates_phase_like_spec_slug(self):
        result = self.run_branch_command(
            "parse-pr-branch",
            "100-phase-2-rollout",
            ["specs/100-rollout/spec.md"],
        )

        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual("spec", json.loads(result.stdout)["branch_type"])

    def test_issue_branch_without_matching_spec_directory_stays_issue(self):
        result = self.run_branch_command(
            "parse-pr-branch",
            "422-chore-update-branch-check",
            ["README.md"],
        )

        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual("issue", json.loads(result.stdout)["branch_type"])

    def test_phase_branch_without_matching_spec_directory_stays_phase(self):
        result = self.run_branch_command(
            "parse-pr-branch",
            "373-my-feature-phase-2-sync-board",
            ["README.md"],
        )

        self.assertEqual(0, result.returncode, result.stderr)
        metadata = json.loads(result.stdout)
        self.assertEqual("phase", metadata["branch_type"])
        self.assertEqual(373, metadata["issue_number"])
        self.assertEqual(2, metadata["phase_number"])

    def test_accepts_matching_changed_spec_directory(self):
        result = self.run_branch_command(
            "validate-spec-branch",
            "005-example-workspace",
            ["specs/005-example-workspace/spec.md"],
        )

        self.assertEqual(0, result.returncode, result.stderr)

    def test_rejects_changes_without_matching_spec_directory(self):
        result = self.run_branch_command(
            "validate-spec-branch",
            "422-feat-accept-ids",
            ["README.md", "specs/004-example-state/spec.md"],
        )

        self.assertNotEqual(0, result.returncode)
        self.assertIn("Spec Kit feature 422", result.stderr)

    def test_rejects_non_spec_branch(self):
        result = self.run_branch_command(
            "validate-spec-branch", "422-chore-update-branch-check", []
        )

        self.assertNotEqual(0, result.returncode)
        self.assertIn("Only Spec Kit branches", result.stderr)


class PhaseTitleFormsTest(unittest.TestCase):
    """Both Phase title forms match their branch (specs/007 contracts/phase-titles.md)."""

    NEW_TITLE = "007 \u00b7 Phase 1: Kickoff \u2014 X"

    def test_new_form_title_matches_its_phase_number(self):
        self.assertTrue(pr_conventions.phase_title_matches_number(self.NEW_TITLE, 1))

    def test_old_form_title_still_matches(self):
        self.assertTrue(
            pr_conventions.phase_title_matches_number("Phase 2: Board views", 2)
        )

    def test_the_roadmap_id_is_never_read_as_a_phase_number(self):
        self.assertFalse(
            pr_conventions.phase_title_matches_number(
                "002 \u00b7 Phase 1: Kickoff \u2014 X", 2
            )
        )

    def test_a_title_without_the_colon_does_not_match(self):
        self.assertFalse(
            pr_conventions.phase_title_matches_number("007 \u00b7 Phase 1 Kickoff", 1)
        )

    def test_githubs_suggested_branch_for_a_new_form_title_validates(self):
        metadata = pr_conventions.parse_branch("212-007-phase-1-kickoff-x")

        self.assertEqual("phase", metadata.branch_type)
        self.assertEqual(1, metadata.phase_number)
        pr_conventions.validate_issue(metadata, self.NEW_TITLE, "OPEN")

    def test_branch_for_the_old_form_title_validates(self):
        metadata = pr_conventions.parse_branch("212-phase-2-board-views")

        pr_conventions.validate_issue(metadata, "Phase 2: Board views", "OPEN")

    def test_branch_for_another_phase_is_rejected_for_the_new_form_title(self):
        metadata = pr_conventions.parse_branch("212-phase-2-board-views")

        with self.assertRaises(pr_conventions.ConventionError):
            pr_conventions.validate_issue(metadata, self.NEW_TITLE, "OPEN")


class PhaseReferenceTest(unittest.TestCase):
    def test_appends_a_non_closing_reference(self):
        body, changed = pr_conventions.ensure_phase_reference("## Summary\n\nPhase work.\n", 11)

        self.assertTrue(changed)
        self.assertEqual("## Summary\n\nPhase work.\n\nPart of #11\n", body)
        self.assertFalse(pr_conventions.has_closing_reference(body, 11))

    def test_keeps_an_existing_part_of_reference(self):
        original = "Part of #11\n"

        self.assertEqual((original, False), pr_conventions.ensure_phase_reference(original, 11))

    def test_keeps_other_non_closing_references(self):
        for original in ("Refs #11\n", "Related to #11\n", "Relates to #11\n"):
            with self.subTest(original=original):
                self.assertEqual(
                    (original, False), pr_conventions.ensure_phase_reference(original, 11)
                )

    def test_leaves_an_author_written_closing_keyword_alone(self):
        # The Phase sync reopens a Phase with unchecked tasks, so it is not rewritten.
        original = "Closes #11\n"

        self.assertEqual((original, False), pr_conventions.ensure_phase_reference(original, 11))

    def test_a_reference_to_another_issue_does_not_count(self):
        body, changed = pr_conventions.ensure_phase_reference("Part of #110\n", 11)

        self.assertTrue(changed)
        self.assertTrue(body.endswith("Part of #11\n"))

    def test_update_body_phase_flag_writes_part_of(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "body.md"
            output = Path(directory) / "out.md"
            source.write_text("Phase work.\n", encoding="utf-8")
            result = subprocess.run(
                [sys.executable, str(SCRIPT), "update-body", "11", "--phase",
                 "--body-file", str(source), "--output-file", str(output)],
                capture_output=True, text=True, check=False,
            )

            self.assertEqual(0, result.returncode, result.stderr)
            self.assertEqual("updated", result.stdout.strip())
            self.assertIn("Part of #11", output.read_text(encoding="utf-8"))
            self.assertNotIn("Closes", output.read_text(encoding="utf-8"))

    def test_the_workflow_passes_phase_for_phase_branches_only(self):
        text = (SCRIPT.parent.parent / ".github/workflows/pr-conventions.yml").read_text(
            encoding="utf-8"
        )

        self.assertIn("steps.branch.outputs.branch-type == 'phase'", text)
        self.assertIn("--phase", text)

    def test_the_workflow_checks_the_door_line_before_the_rule_change_step_on_every_branch_type(self):
        text = (SCRIPT.parent.parent / ".github/workflows/pr-conventions.yml").read_text(
            encoding="utf-8"
        )
        steps = text.split("\n      - ")
        # The rule change step follows it (and runs always), so the door step is the second last.
        last = steps[-2]

        self.assertIn("check-merge-danger", last)
        self.assertIn('--body-file "$body_file"', last)
        self.assertIn('"$BRANCH_NAME"', last)
        self.assertNotIn("${{", last.split("run:")[1])  # inputs come in through env: only
        self.assertNotIn("if:", last.split("run:")[0])
        self.assertEqual(1, text.count("pr_conventions.py check-merge-danger"))
        self.assertIn("env -u GH_TOKEN python3", last)


FILLED_BODY = """Closes #12

## Merge danger

**Door:** two-way — revert the commit.

**Blast radius:** the docs page only.
"""


class MergeDangerDoorTest(unittest.TestCase):
    def check(self, body, branch="12-chore-add-template"):
        return pr_conventions.check_merge_danger_door(body, branch)

    def test_accepts_one_way_and_two_way(self):
        for line in ("**Door:** one-way — a published file cannot be recalled",
                     "**Door:** two-way",
                     "Door: two-way - revert it",
                     "**Door: one-way**",
                     "Door: two-way (behind a flag)",
                     "- **Door**: two-way",
                     "* Door: one-way",
                     "   Door: two-way"):
            with self.subTest(line=line):
                self.assertIn(self.check(f"text\n\n{line}\n"), ("one-way", "two-way"))

    def test_accepts_the_filled_example(self):
        self.assertEqual("two-way", self.check(FILLED_BODY))

    def test_rejects_a_body_without_a_door_line(self):
        with self.assertRaisesRegex(pr_conventions.ConventionError, "^Merge danger check failed"):
            self.check("Closes #12\n\n## Summary\n\nA change.\n")

    def test_rejects_the_unfilled_placeholder_and_unknown_values(self):
        for line in ("**Door:** one-way | two-way — <how a mistake is undone>",
                     "**Door:** maybe",
                     "**Door:** one-wayish",
                     "**Door:**",
                     "The Door: two-way line",
                     "**Door:** one-way, two-way",
                     "    Door: two-way"):
            with self.subTest(line=line):
                with self.assertRaises(pr_conventions.ConventionError):
                    self.check(f"text\n\n{line}\n")

    def test_a_door_line_hidden_in_a_comment_or_code_block_does_not_count(self):
        for body in ("<!-- **Door:** two-way -->\n",
                     "<!-- start\n**Door:** two-way\n-->\n",
                     "<!-- never closed\n\n**Door:** two-way\n",
                     "```\n**Door:** two-way\n```\n",
                     "~~~markdown\nDoor: one-way\n~~~\n",
                     "````\n```\nDoor: one-way\n````\n",
                     "x\u2028Door: two-way\n"):
            with self.subTest(body=body):
                with self.assertRaises(pr_conventions.ConventionError):
                    self.check(body)

    def test_fence_closing_rules(self):
        hidden = ("```\n``` x\nDoor: two-way\n```\n",   # text after a marker does not close
                  "~~~\n```\nDoor: two-way\n~~~\n")     # another character does not close
        for body in hidden:
            with self.subTest(body=body):
                with self.assertRaises(pr_conventions.ConventionError):
                    self.check(body)
        shown = ("```\ncode\n```\nDoor: two-way\n",
                 "```\ncode\n  ```  \nDoor: two-way\n")  # spaces around the closing marker
        for body in shown:
            with self.subTest(body=body):
                self.assertEqual("two-way", self.check(body))

    def test_a_door_line_after_a_closed_comment_counts(self):
        self.assertEqual("one-way", self.check("<!-- hint -->\n**Door:** one-way — why\n"))

    def test_a_comment_opener_in_inline_code_still_hides_the_door_line_and_the_error_says_so(self):
        body = "Mentions the `<!--` opener.\n\n**Door:** two-way — docs only\n"
        with self.assertRaises(pr_conventions.ConventionError) as raised:
            self.check(body)
        self.assertIn(pr_conventions.COMMENT_OPENER_HINT, str(raised.exception))
        self.assertIn("even inside backticks", str(raised.exception))

    def test_a_missing_door_line_without_a_backticked_opener_gets_no_hint(self):
        for body in ("Closes #12\n\n## Summary\n\nA change.\n",
                     "A bare <!-- opener closed by --> here.\n",
                     "A `code span` and `<!-` and `-` apart.\n"):
            with self.subTest(body=body):
                with self.assertRaises(pr_conventions.ConventionError) as raised:
                    self.check(body)
                self.assertNotIn("backticks", str(raised.exception))
                self.assertTrue(str(raised.exception).endswith(
                    "see docs/review-and-approvals.md#merge-danger."))

    def test_the_hint_never_echoes_the_body(self):
        with self.assertRaises(pr_conventions.ConventionError) as raised:
            self.check("secret-marker `a <!-- secret-marker b`\n")
        self.assertNotIn("secret-marker", str(raised.exception))

    def test_a_comment_opener_still_hides_the_door_line_in_every_shape(self):
        for body in ("<!-- open\nDoor: two-way\n",
                     "text\n<!-- open\n\n```\n```\nDoor: two-way\n",
                     "```\n<!--\n```\n\nDoor: one-way\n",
                     "<b>Note</b> example:\n```\nDoor: two-way\n```\n",
                     "<b\n```\nDoor: two-way\n```\n",
                     "\\`<!-- x `\nDoor: two-way\n-->\n",
                     "x `y\nz` <!-- `\nDoor: two-way\n-->\n",
                     "<a title=\"`\"><!-- x `\nDoor: two-way\n-->\n",
                     "<https://example.com/`><!-- x `\nDoor: two-way\n-->\n",
                     "see <https://example.com/`><!-- x `\nDoor: two-way\n-->\n",
                     "see <a title=\"`\"><!-- x `\nDoor: two-way\n-->\n",
                     "a <span title='\n`'>x <!-- `\nDoor: two-way\n-->\n",
                     "<pre>\n\n`<!--`\nDoor: two-way\n-->\n</pre>\n"):
            with self.subTest(body=body):
                with self.assertRaises(pr_conventions.ConventionError):
                    self.check(body)

    def test_the_bootstrap_pull_request_is_exempt(self):
        for branch in ("3-chore-bootstrap", "3-chore-bootstrap-project"):
            self.assertIsNone(pr_conventions.check_merge_danger_door(
                "Closes #3\n", branch, base_bootstrapped=False))

    def test_a_bootstrap_named_branch_against_a_bootstrapped_base_is_not_exempt(self):
        with self.assertRaises(pr_conventions.ConventionError):
            pr_conventions.check_merge_danger_door(
                "Closes #3\n", "3-chore-bootstrap", base_bootstrapped=True)

    def test_spec_branches_are_checked(self):
        with self.assertRaises(pr_conventions.ConventionError):
            self.check("Spec and plan.\n", "008-example-feature")

    def test_the_bootstrap_pattern_matches_bootstrap_steps(self):
        sys.path.insert(0, str(SCRIPT.parent))
        import bootstrap_steps  # noqa: PLC0415  (a long import chain, so only the test loads it)

        self.assertEqual(bootstrap_steps.BRANCH_PATTERN.pattern,
                         pr_conventions.BOOTSTRAP_BRANCH_PATTERN.pattern)

    def test_the_error_never_echoes_the_body(self):
        body = "::set-output name=x::y\n**Door:** sideways\n"
        with self.assertRaises(pr_conventions.ConventionError) as caught:
            self.check(body)
        self.assertNotIn("::", str(caught.exception))
        self.assertNotIn("sideways", str(caught.exception))

    def test_cli_exit_codes(self):
        with tempfile.TemporaryDirectory() as directory:
            body = Path(directory) / "body.md"
            for text, code in ((FILLED_BODY, 0), ("No door.\n", 1)):
                body.write_text(text, encoding="utf-8")
                result = subprocess.run(
                    [sys.executable, str(SCRIPT), "check-merge-danger", "12-chore-add-template",
                     "--body-file", str(body)],
                    capture_output=True, text=True, check=False,
                )
                self.assertEqual(code, result.returncode, result.stderr)


RULE_MAP = """# Rule map

| Rule | Where | Kind | Enforcer | Notes |
| --- | --- | --- | --- | --- |
| **A rule.** | docs/mapped.md | check | scripts/x.py | |
| **Another rule.** | AGENTS.md | judgment | | why |
"""


class RuleChangeLineTest(unittest.TestCase):
    def check(self, body, paths=("AGENTS.md",), branch="12-chore-add-template",
              where=(), generated=()):
        return pr_conventions.check_rule_change(body, branch, list(paths), where, generated)

    def test_is_not_applicable_when_no_rule_file_changed(self):
        for paths in (["README.md"], ["scripts/x.py"], [], ["docs/other.md"]):
            with self.subTest(paths=paths):
                self.assertEqual("not applicable", self.check("No line.\n", paths))

    def test_applies_to_each_kind_of_rule_file(self):
        for path in ("AGENTS.md", "agent-definitions/tdd-implementer.md",
                     ".agents/skills/my-skill/SKILL.md", ".agents/skills/vendored/refs/a.md",
                     "docs/rule-map.md"):
            with self.subTest(path=path):
                with self.assertRaises(pr_conventions.ConventionError):
                    self.check("No line.\n", [path])

    def test_a_generated_skill_does_not_apply_but_a_vendored_one_does(self):
        generated = {".agents/skills/speckit-plan/SKILL.md"}
        self.assertEqual("not applicable", self.check(
            "No line.\n", [".agents/skills/speckit-plan/SKILL.md"], generated=generated))
        with self.assertRaises(pr_conventions.ConventionError):
            self.check("No line.\n", [".agents/skills/code-review-and-quality/SKILL.md"],
                       generated=generated)

    def test_a_file_in_the_rule_map_where_column_applies(self):
        where = pr_conventions.rule_map_where_paths(RULE_MAP)
        self.assertEqual({"docs/mapped.md", "AGENTS.md"}, set(where))
        with self.assertRaises(pr_conventions.ConventionError):
            self.check("No line.\n", ["docs/mapped.md"], where=where)

    def test_where_cells_may_be_in_backticks_or_a_link(self):
        table = ("| Rule | Where | Kind | Enforcer | Notes |\n| --- | --- | --- | --- | --- |\n"
                 "| **A.** | `docs/a.md` | check | x | |\n"
                 "| **B.** | [docs/b.md](../docs/b.md) | check | x | |\n"
                 "| **C.** | [the skill](.agents/skills/s/SKILL.md) | check | x | |\n")
        self.assertEqual(["docs/a.md", "docs/b.md", ".agents/skills/s/SKILL.md"],
                         pr_conventions.rule_map_where_paths(table))

    def test_every_row_of_the_real_rule_map_has_a_where_that_parses_to_a_file(self):
        root = SCRIPT.parent.parent
        rule_map = root / "docs" / "rule-map.md"
        if not rule_map.is_file():
            self.skipTest("no docs/rule-map.md")
        text = rule_map.read_text(encoding="utf-8")
        rows = [line for line in text.splitlines()
                if line.startswith("| ") and not line.startswith(("| Rule ", "| ---"))]
        where = pr_conventions.rule_map_where_paths(text)
        self.assertEqual(len(rows), len(where))
        for path in where:
            with self.subTest(path=path):
                self.assertTrue((root / path).is_file())

    def test_an_empty_or_missing_rule_map_has_no_where_files(self):
        self.assertEqual([], list(pr_conventions.rule_map_where_paths("")))

    def test_a_comment_opener_in_inline_code_still_hides_the_rule_change_line_and_the_error_says_so(
            self):
        body = "Mentions the `<!--` opener.\n\n**Rule change:** none\n"
        with self.assertRaises(pr_conventions.ConventionError) as raised:
            self.check(body)
        self.assertIn(pr_conventions.COMMENT_OPENER_HINT, str(raised.exception))

    def test_a_missing_rule_change_line_without_a_backticked_opener_gets_no_hint(self):
        for body in ("No line.\n", "A bare <!-- opener closed by --> here.\n"):
            with self.subTest(body=body):
                with self.assertRaises(pr_conventions.ConventionError) as raised:
                    self.check(body)
                self.assertNotIn("backticks", str(raised.exception))
                self.assertTrue(str(raised.exception).endswith(
                    "see docs/review-and-approvals.md#merge-danger."))

    def test_accepts_the_three_forms(self):
        for line in ("**Rule change:** none",
                     "**Rule change:** none - wording only",
                     "Rule change: check - scripts/pr_conventions.py",
                     "**Rule change:** check: scripts/pr_conventions.py",
                     "**Rule change:** prose: a human call",
                     "- **Rule change**: prose - no check can judge tone",
                     "**Rule change:** prose \u2014 a human call"):
            with self.subTest(line=line):
                self.assertIn(self.check(f"text\n\n{line}\n"), ("none", "check", "prose"))

    def test_rejects_a_missing_line_the_template_line_and_placeholders(self):
        for line in ("",
                     "**Rule change:** none | check - <enforcer> | prose - <why no check can enforce it>",
                     "**Rule change:** check - <enforcer>",
                     "**Rule change:** prose - <why>",
                     "**Rule change:** check -",
                     "**Rule change:** check",
                     "**Rule change:** prose -   ",
                     "**Rule change:** maybe",
                     "**Rule change:**",
                     "    Rule change: none"):
            with self.subTest(line=line):
                with self.assertRaises(pr_conventions.ConventionError):
                    self.check(f"text\n\n{line}\n")

    def test_a_line_hidden_in_a_comment_or_code_block_does_not_count(self):
        for body in ("<!-- **Rule change:** none -->\n", "```\nRule change: none\n```\n"):
            with self.subTest(body=body):
                with self.assertRaises(pr_conventions.ConventionError):
                    self.check(body)

    def test_the_bootstrap_pull_request_is_exempt(self):
        self.assertIsNone(pr_conventions.check_rule_change(
            "Closes #3\n", "3-chore-bootstrap", ["AGENTS.md"], base_bootstrapped=False))

    def test_a_bootstrap_named_branch_against_a_bootstrapped_base_is_not_exempt(self):
        with self.assertRaises(pr_conventions.ConventionError):
            pr_conventions.check_rule_change(
                "Closes #3\n", "3-chore-bootstrap", ["AGENTS.md"], base_bootstrapped=True)

    def test_more_files_carry_rules(self):
        for path in ("CLAUDE.md", ".specify/memory/constitution.md", ".specify/extensions.yml",
                     ".github/pull_request_template.md"):
            with self.subTest(path=path):
                with self.assertRaises(pr_conventions.ConventionError):
                    self.check("No line.\n", [path])

    def test_a_changed_manifest_makes_generated_files_rule_files(self):
        generated = {".agents/skills/speckit-plan/SKILL.md"}
        manifest = ".specify/integrations/speckit.manifest.json"
        with self.assertRaises(pr_conventions.ConventionError):
            self.check("No line.\n", [".agents/skills/speckit-plan/SKILL.md", manifest],
                       generated=generated)

    def test_messages_never_echo_the_body_or_file_names(self):
        body = "::set-output name=x::y\n**Rule change:** sideways\n"
        with self.assertRaises(pr_conventions.ConventionError) as caught:
            self.check(body, ["AGENTS.md", "docs/secret-name.md"])
        self.assertNotIn("::", str(caught.exception))
        self.assertNotIn("sideways", str(caught.exception))
        self.assertNotIn("secret-name", str(caught.exception))
        self.assertNotIn("AGENTS.md", str(caught.exception))

    def test_the_cli_exempts_a_bootstrap_branch_only_while_the_base_has_no_constitution(self):
        constitution = SCRIPT.parent.parent / ".specify" / "memory" / "constitution.md"
        bootstrapped = constitution.is_file()
        with tempfile.TemporaryDirectory() as directory:
            body = Path(directory) / "body.md"
            paths = Path(directory) / "paths"
            body.write_text("No line.\n", encoding="utf-8")
            paths.write_text("AGENTS.md\n", encoding="utf-8")
            result = subprocess.run(
                [sys.executable, str(SCRIPT), "check-rule-change", "3-chore-bootstrap",
                 "--body-file", str(body), "--changed-paths-file", str(paths)],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(1 if bootstrapped else 0, result.returncode, result.stderr)

    def test_cli_exit_codes(self):
        with tempfile.TemporaryDirectory() as directory:
            body = Path(directory) / "body.md"
            paths = Path(directory) / "paths"
            cases = ((["AGENTS.md"], "**Rule change:** none\n", 0),
                     (["AGENTS.md"], "No line.\n", 1),
                     (["README.md"], "No line.\n", 0))
            for changed, text, code in cases:
                body.write_text(text, encoding="utf-8")
                paths.write_text("\n".join(changed) + "\n", encoding="utf-8")
                result = subprocess.run(
                    [sys.executable, str(SCRIPT), "check-rule-change", "12-chore-add-template",
                     "--body-file", str(body), "--changed-paths-file", str(paths)],
                    capture_output=True, text=True, check=False,
                )
                self.assertEqual(code, result.returncode, result.stderr)

    def test_the_workflow_step_runs_always_and_fails_closed(self):
        text = (SCRIPT.parent.parent / ".github/workflows/pr-conventions.yml").read_text(
            encoding="utf-8"
        )
        step = text.split("\n      - ")[-1]

        self.assertEqual(1, text.count("pr_conventions.py check-rule-change"))
        self.assertIn("if: ${{ !cancelled() }}", step.split("run:")[0])
        self.assertIn("env -u GH_TOKEN python3", step)
        self.assertIn("$RUNNER_TEMP", step)
        self.assertIn("--changed-paths-file", step)
        self.assertIn("--body-file", step)
        self.assertIn("previous_filename", step)
        self.assertNotIn("wc -l", step)
        self.assertIn("--slurp", step)
        self.assertIn("map(length) | add", step)
        self.assertRegex(step, r'-ge 3000|>= 3000')
        # the count compares the API's file count with filenames only, and fails closed
        self.assertRegex(step, r'-lt "\$CHANGED_FILES"[^\n]*\n(?:[^\n]*\n)*?\s*exit 1')
        self.assertIn("-ge 3000", step)
        self.assertNotIn("${{", step.split("run:")[1])


if __name__ == "__main__":
    unittest.main()
