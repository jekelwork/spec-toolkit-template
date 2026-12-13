import importlib.util
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import call, patch


SCRIPT_PATH = Path(__file__).with_name("check_spec_pr_phases.py")
SPEC = importlib.util.spec_from_file_location("check_spec_pr_phases", SCRIPT_PATH)
check = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(check)

FEATURE = "specs/005-boards"


class Args:
    allow_label = check.ALLOW_LABEL
    base_ref = "origin/main"


class CheckSpecPrPhasesTest(unittest.TestCase):
    def test_flags_new_tasks_with_plan_in_same_pr(self):
        changes = [("added", f"{FEATURE}/plan.md"), ("added", f"{FEATURE}/tasks.md")]

        self.assertEqual([FEATURE], check.find_combined_features(changes))

    def test_allows_spec_and_plan_without_tasks(self):
        changes = [("added", f"{FEATURE}/spec.md"), ("added", f"{FEATURE}/plan.md")]

        self.assertEqual([], check.find_combined_features(changes))

    def test_allows_tasks_only_pr(self):
        changes = [("added", f"{FEATURE}/tasks.md")]

        self.assertEqual([], check.find_combined_features(changes))

    def test_allows_editing_existing_tasks_with_plan(self):
        changes = [("modified", f"{FEATURE}/plan.md"), ("modified", f"{FEATURE}/tasks.md")]

        self.assertEqual([], check.find_combined_features(changes))

    def test_features_are_checked_independently(self):
        changes = [
            ("added", "specs/005-boards/tasks.md"),
            ("modified", "specs/006-issues/plan.md"),
        ]

        self.assertEqual([], check.find_combined_features(changes))

    def run_pr_files(self, stdin, labels="", missing=None):
        with patch.object(check, "missing_on_ref", return_value=missing or []) as missing_on_ref:
            with patch("sys.stdin", io.StringIO(stdin)), patch.dict(os.environ, {"LABELS": labels}):
                with patch("sys.stderr", io.StringIO()), patch("sys.stdout", io.StringIO()):
                    code = check.run_pr_files(Args())
        self.missing_calls = missing_on_ref.call_args_list
        return code

    def test_renamed_or_copied_tasks_count_as_new(self):
        for status in ("renamed", "copied"):
            with self.subTest(status=status):
                changes = [
                    ("modified", "README.md"),
                    (status, f"{FEATURE}/tasks.md"),
                    ("modified", f"{FEATURE}/plan.md"),
                ]

                self.assertEqual([FEATURE], check.find_combined_features(changes))

    def test_a_file_before_the_feature_files_does_not_end_the_scan(self):
        changes = [("modified", "README.md"), ("added", f"{FEATURE}/tasks.md")]

        self.assertEqual({FEATURE: ["plan.md"]}, self.unmerged(changes, ["plan.md"]))

    def unmerged(self, changes, missing):
        with patch.object(check, "missing_on_ref", return_value=missing):
            return check.find_unmerged_plan_features(changes, "origin/main")

    def test_pr_files_fails_for_a_renamed_or_copied_tasks_with_a_plan_change(self):
        for status in ("renamed", "copied"):
            with self.subTest(status=status):
                stdin = f"modified\t{FEATURE}/plan.md\n{status}\t{FEATURE}/tasks.md\n"

                self.assertEqual(1, self.run_pr_files(stdin))

    def test_pr_files_fails_for_a_renamed_or_copied_tasks_when_the_plan_is_not_on_base(self):
        for status in ("renamed", "copied"):
            with self.subTest(status=status):
                stdin = f"{status}\t{FEATURE}/tasks.md\n"

                self.assertEqual(1, self.run_pr_files(stdin, missing=["plan.md"]))

    def test_pr_files_asks_for_the_feature_on_the_base_ref(self):
        self.run_pr_files(f"added\t{FEATURE}/tasks.md\n")

        self.assertEqual([call(FEATURE, "origin/main")], self.missing_calls)

    def test_pr_files_fails_for_combined_pr(self):
        stdin = f"added\t{FEATURE}/plan.md\nadded\t{FEATURE}/tasks.md\n"

        self.assertEqual(1, self.run_pr_files(stdin))

    def test_allow_label_overrides(self):
        stdin = f"added\t{FEATURE}/plan.md\nadded\t{FEATURE}/tasks.md\n"

        self.assertEqual(0, self.run_pr_files(stdin, labels=f"docs,{check.ALLOW_LABEL}"))

    def test_tasks_only_pr_fails_when_plan_not_on_base(self):
        stdin = f"added\t{FEATURE}/tasks.md\n"

        self.assertEqual(1, self.run_pr_files(stdin, missing=["plan.md"]))

    def test_tasks_only_pr_passes_when_plan_on_base(self):
        stdin = f"added\t{FEATURE}/tasks.md\n"

        self.assertEqual(0, self.run_pr_files(stdin, missing=[]))

    def test_allow_label_skips_unmerged_plan_check(self):
        stdin = f"added\t{FEATURE}/tasks.md\n"

        self.assertEqual(
            0, self.run_pr_files(stdin, labels=check.ALLOW_LABEL, missing=["spec.md", "plan.md"])
        )

    def test_editing_existing_tasks_skips_base_check(self):
        stdin = f"modified\t{FEATURE}/tasks.md\n"

        self.assertEqual(0, self.run_pr_files(stdin, missing=["plan.md"]))

    @patch.object(check.subprocess, "run")
    def test_plan_merged_reports_missing_files(self, run):
        run.return_value.returncode = 1
        args = type("A", (), {"feature": FEATURE, "ref": "origin/main"})()

        with patch("sys.stderr", io.StringIO()):
            self.assertEqual(1, check.run_plan_merged(args))

    @patch.object(check.subprocess, "run")
    def test_plan_merged_message_names_the_principle_not_its_number(self, run):
        # An adopter's constitution numbers its principles freely; refer to them by name.
        run.return_value.returncode = 1
        args = type("A", (), {"feature": FEATURE, "ref": "origin/main"})()

        with patch("sys.stderr", io.StringIO()) as stderr:
            check.run_plan_merged(args)

        self.assertNotRegex(stderr.getvalue(), r"constitution [IVX]+\b")
        self.assertIn("Git workflow principle", stderr.getvalue())

    @patch.object(check.subprocess, "run")
    def test_plan_merged_passes_when_files_exist(self, run):
        run.return_value.returncode = 0
        args = type("A", (), {"feature": FEATURE, "ref": "origin/main"})()

        with patch("sys.stdout", io.StringIO()):
            self.assertEqual(0, check.run_plan_merged(args))


class RealGitTest(unittest.TestCase):
    """The plan-merged check against real objects: a clone of a local bare `origin`."""

    # Git variables that would point git at another repository or object store.
    INHERITED_GIT_ENV = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY",
                         "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_COMMON_DIR")

    def setUp(self):
        # Isolate from the user's and system git config (signing, hooks, default branch) and
        # from an inherited repository location; the production code inherits os.environ.
        environment = patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": os.devnull,
                                              "GIT_CONFIG_NOSYSTEM": "1"})
        environment.start()
        self.addCleanup(environment.stop)
        for name in self.INHERITED_GIT_ENV:
            os.environ.pop(name, None)  # patch.dict restores them on cleanup
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        base = Path(directory.name).resolve()
        self.remote, self.work = base / "origin.git", base / "work"
        self.git(base, "init", "-q", "--bare", "-b", "main", str(self.remote))
        self.git(base, "clone", "-q", str(self.remote), str(self.work))
        self.git(self.work, "checkout", "-q", "-b", "main")
        self.git(self.work, "config", "user.name", "Test")
        self.git(self.work, "config", "user.email", "test@example.com")
        self.git(self.work, "config", "commit.gpgsign", "false")
        previous = os.getcwd()
        os.chdir(self.work)  # the check runs git in the current directory
        self.addCleanup(os.chdir, previous)

    @staticmethod
    def git(cwd, *args):
        return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True,
                              text=True).stdout

    def publish(self, *paths):
        """Commit the files and push them to origin/main."""
        for path in paths:
            target = self.work / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("x\n")
        self.git(self.work, "add", "--", *paths)
        self.git(self.work, "commit", "-q", "-m", "files")
        self.git(self.work, "push", "-q", "origin", "main")

    def run_plan_merged(self, feature, ref="origin/main"):
        args = type("A", (), {"feature": feature, "ref": ref})()
        out, err = io.StringIO(), io.StringIO()
        with patch("sys.stdout", out), patch("sys.stderr", err):
            code = check.run_plan_merged(args)
        return code, out.getvalue(), err.getvalue()

    def test_missing_on_ref_is_empty_when_both_design_files_are_on_the_ref(self):
        self.publish(f"{FEATURE}/spec.md", f"{FEATURE}/plan.md")

        self.assertEqual([], check.missing_on_ref(FEATURE, "origin/main"))

    def test_missing_on_ref_names_each_file_that_is_not_there(self):
        self.publish(f"{FEATURE}/spec.md")

        self.assertEqual(["plan.md"], check.missing_on_ref(FEATURE, "origin/main"))
        self.assertEqual(["spec.md", "plan.md"], check.missing_on_ref("specs/other", "origin/main"))

    def test_a_file_only_in_the_working_tree_is_not_on_the_ref(self):
        self.publish(f"{FEATURE}/spec.md", f"{FEATURE}/plan.md")
        (self.work / "specs/006-new").mkdir(parents=True)
        (self.work / "specs/006-new/spec.md").write_text("x\n")

        self.assertEqual(["spec.md", "plan.md"], check.missing_on_ref("specs/006-new", "origin/main"))

    def test_plan_merged_passes_when_both_files_are_on_origin_main(self):
        self.publish(f"{FEATURE}/spec.md", f"{FEATURE}/plan.md")

        code, out, err = self.run_plan_merged(FEATURE)

        self.assertEqual(0, code, err)
        self.assertIn("spec.md and plan.md are on origin/main", out)

    def test_plan_merged_names_the_missing_file(self):
        self.publish(f"{FEATURE}/spec.md")

        code, out, err = self.run_plan_merged(FEATURE)

        self.assertEqual(1, code)
        self.assertIn(f"{FEATURE}: plan.md not found on origin/main", err)
        self.assertNotIn("spec.md not found", err)

    def test_plan_merged_accepts_a_feature_path_with_a_trailing_slash(self):
        self.publish(f"{FEATURE}/spec.md", f"{FEATURE}/plan.md")

        code, out, err = self.run_plan_merged(f"{FEATURE}/")

        self.assertEqual(0, code, err)
        self.assertIn(f"{FEATURE}: spec.md and plan.md are on", out)

    def test_read_on_ref_reads_a_committed_file_and_gives_none_for_a_missing_one(self):
        self.publish(f"{FEATURE}/plan.md")

        self.assertEqual("x\n", check.read_on_ref("origin/main", f"{FEATURE}/plan.md"))
        self.assertIsNone(check.read_on_ref("origin/main", f"{FEATURE}/spec.md"))
        self.assertIsNone(check.read_on_ref("origin/no-such-ref", f"{FEATURE}/plan.md"))

    def cli(self, *args, stdin="", labels=""):
        """Run the script as the skill and CI do, in the working clone."""
        env = {**os.environ, "LABELS": labels}
        result = subprocess.run([sys.executable, str(SCRIPT_PATH), *args], cwd=self.work, env=env,
                                input=stdin, capture_output=True, text=True)
        return result.returncode, result.stdout, result.stderr

    def test_plan_merged_reads_origin_main_when_no_ref_is_given(self):
        self.publish(f"{FEATURE}/spec.md", f"{FEATURE}/plan.md")
        self.git(self.work, "checkout", "-q", "-b", "topic")
        self.git(self.work, "rm", "-q", "--", f"{FEATURE}/spec.md", f"{FEATURE}/plan.md")
        self.git(self.work, "commit", "-q", "-m", "remove on the branch only")

        code, out, err = self.cli("plan-merged", "--feature", FEATURE)
        self.assertEqual(0, code, err)
        self.assertIn("are on origin/main", out)

        code, _, err = self.cli("plan-merged", "--feature", "specs/other")
        self.assertEqual(1, code)
        self.assertIn("specs/other: spec.md, plan.md not found on origin/main", err)

    def test_pr_files_reads_origin_main_when_no_base_ref_is_given(self):
        self.publish(f"{FEATURE}/spec.md", f"{FEATURE}/plan.md")
        stdin = f"added\t{FEATURE}/tasks.md\n"

        self.assertEqual(0, self.cli("pr-files", stdin=stdin)[0])

        code, _, err = self.cli("pr-files", stdin="added\tspecs/other/tasks.md\n")
        self.assertEqual(1, code)
        self.assertIn("not found on origin/main", err)

    def test_pr_files_allows_the_combined_spec_pr_approved_label_by_default(self):
        stdin = f"added\t{FEATURE}/plan.md\nadded\t{FEATURE}/tasks.md\n"

        self.assertEqual(1, self.cli("pr-files", stdin=stdin, labels="docs")[0])
        code, out, err = self.cli(
            "pr-files", stdin=stdin, labels="docs,combined-spec-pr-approved"
        )
        self.assertEqual(0, code, err)
        self.assertIn("Allowed by label 'combined-spec-pr-approved'", out)

    def test_pr_files_names_the_default_allow_label_in_its_failure(self):
        stdin = f"added\t{FEATURE}/plan.md\nadded\t{FEATURE}/tasks.md\n"

        _, _, err = self.cli("pr-files", stdin=stdin)

        self.assertIn("add the 'combined-spec-pr-approved' label", err)

    def test_blast_radius_section_reads_the_base_plan_from_origin_main_by_default(self):
        # The feature is not in this repository's checkout, so a modified plan is judged by its base.
        feature = "specs/999-cli-probe"
        self.assertFalse((check.ROOT / feature).exists(), "the probe folder must not exist here")
        stdin = f"modified\t{feature}/plan.md\n"
        self.publish(f"{feature}/plan.md")
        self.assertEqual(0, self.cli("blast-radius-section", stdin=stdin)[0])

        (self.work / feature / "plan.md").write_text("# Plan\n\n## Blast radius\n")
        self.git(self.work, "commit", "-qam", "section")
        self.git(self.work, "push", "-q", "origin", "main")
        (self.work / feature / "plan.md").write_text("# Plan\n")  # only this clone's HEAD lacks it
        self.git(self.work, "commit", "-qam", "unpublished removal")

        code, _, err = self.cli("blast-radius-section", stdin=stdin)
        self.assertEqual(1, code)
        self.assertIn(f"{feature}/plan.md", err)

    def test_plan_merged_fetches_so_a_file_pushed_by_someone_else_counts(self):
        other = self.work.parent / "other"
        self.git(self.work.parent, "clone", "-q", str(self.remote), str(other))
        self.git(other, "config", "user.name", "Other")
        self.git(other, "config", "user.email", "other@example.com")
        self.git(other, "config", "commit.gpgsign", "false")
        self.publish(".keep")  # origin/main exists locally, without the feature
        self.git(other, "pull", "-q", "origin", "main")
        for name in ("spec.md", "plan.md"):
            (other / FEATURE).mkdir(parents=True, exist_ok=True)
            (other / FEATURE / name).write_text("x\n")
        self.git(other, "add", "--", FEATURE)
        self.git(other, "commit", "-q", "-m", "feature")
        self.git(other, "push", "-q", "origin", "HEAD:main")

        code, _, err = self.run_plan_merged(FEATURE)

        self.assertEqual(0, code, err)


GOOD_SECTION = (
    "## Blast radius\n\n- Files: scripts/a.py\n- Route: code\n\n"
    "<!-- blast-radius: route=code profile=default compared=3 -->\n"
)


class SpecKitSectionsTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        (self.root / FEATURE).mkdir(parents=True)

    def write(self, name, text):
        (self.root / FEATURE / name).write_text(text)

    def run_check(self, command, stdin, base_plan=None):
        """Run a subcommand; base_plan is the base version of plan.md (None: not on the base)."""
        runner = {"clarify-recorded": check.run_clarify_recorded,
                  "blast-radius-section": check.run_blast_radius_section}[command]
        args = type("A", (), {"base_ref": "origin/main"})()
        out, err = io.StringIO(), io.StringIO()
        with patch("sys.stdin", io.StringIO(stdin)), patch("sys.stdout", out), patch(
            "sys.stderr", err
        ), patch.object(check, "read_on_ref", return_value=base_plan) as read_on_ref, patch.object(
            check, "ROOT", self.root
        ):
            code = runner(args)
        self.read_calls = read_on_ref.call_args_list
        return code, out.getvalue(), err.getvalue()

    def test_blast_radius_reads_the_base_plan_of_a_modified_plan_on_the_base_ref(self):
        self.write("plan.md", "# Plan\n")

        self.run_check("blast-radius-section", f"modified\t{FEATURE}/plan.md\n")

        self.assertEqual([call("origin/main", f"{FEATURE}/plan.md")], self.read_calls)

    def test_blast_radius_does_not_read_the_base_for_an_added_plan(self):
        self.write("plan.md", "# Plan\n\n" + GOOD_SECTION)

        self.run_check("blast-radius-section", f"added\t{FEATURE}/plan.md\n")

        self.assertEqual([], self.read_calls)

    def test_blast_radius_passes_for_the_line_plan_section_writes_when_nothing_is_in_reach(self):
        for line in ("No irreversible failure is in reach.", "No irreversible-failure list is set."):
            with self.subTest(line=line):
                self.write("plan.md", "# Plan\n\n" + GOOD_SECTION.replace(
                    "## Blast radius\n\n", f"## Blast radius\n\n{line}\n"))

                code, _, err = self.run_check("blast-radius-section", f"added\t{FEATURE}/plan.md\n")

                self.assertEqual(0, code, err)

    def test_clarify_recorded_fails_for_added_plan_without_clarifications(self):
        self.write("spec.md", "# Spec\n\n## Stories\n")

        code, _, err = self.run_check("clarify-recorded", f"added\t{FEATURE}/plan.md\n")

        self.assertEqual(1, code)
        self.assertIn("clarify_record.py", err)
        self.assertIn(FEATURE, err)

    def test_clarify_recorded_passes_with_the_section(self):
        self.write("spec.md", "# Spec\n\n## Clarifications\n\n- None (no questions, 2026-12-11)\n")

        code, _, err = self.run_check("clarify-recorded", f"added\t{FEATURE}/plan.md\n")

        self.assertEqual(0, code, err)

    def test_clarify_recorded_ignores_a_heading_in_a_code_fence(self):
        self.write("spec.md", "# Spec\n\n```\n## Clarifications\n```\n")

        code, _, _ = self.run_check("clarify-recorded", f"added\t{FEATURE}/plan.md\n")

        self.assertEqual(1, code)

    def test_renamed_and_copied_plans_are_checked_like_added_ones(self):
        self.write("spec.md", "# Spec\n")
        self.write("plan.md", "# Plan\n")
        for status in ("renamed", "copied"):
            with self.subTest(status=status):
                stdin = f"{status}\t{FEATURE}/plan.md\n"
                self.assertEqual(1, self.run_check("clarify-recorded", stdin)[0])
                self.assertEqual(1, self.run_check("blast-radius-section", stdin)[0])

    def test_clarify_recorded_ignores_a_modified_plan(self):
        self.write("spec.md", "# Spec\n")

        code, _, _ = self.run_check("clarify-recorded", f"modified\t{FEATURE}/plan.md\n")

        self.assertEqual(0, code)

    def test_clarify_recorded_fails_when_spec_is_missing(self):
        code, _, err = self.run_check("clarify-recorded", f"added\t{FEATURE}/plan.md\n")

        self.assertEqual(1, code)
        self.assertIn("clarify_record.py", err)

    def test_blast_radius_fails_for_added_plan_without_the_section(self):
        self.write("plan.md", "# Plan\n")

        code, _, err = self.run_check("blast-radius-section", f"added\t{FEATURE}/plan.md\n")

        self.assertEqual(1, code)
        self.assertIn("blast-radius-plan", err)

    def test_blast_radius_passes_for_added_plan_with_a_good_section(self):
        self.write("plan.md", "# Plan\n\n" + GOOD_SECTION)

        code, _, err = self.run_check("blast-radius-section", f"added\t{FEATURE}/plan.md\n")

        self.assertEqual(0, code, err)

    def test_blast_radius_fails_for_a_section_with_a_line_the_script_did_not_write(self):
        self.write("plan.md", "# Plan\n\n" + GOOD_SECTION.replace("- Route", "Hand written\n- Route"))

        code, _, err = self.run_check("blast-radius-section", f"added\t{FEATURE}/plan.md\n")

        self.assertEqual(1, code)
        self.assertIn("blast-radius-plan", err)

    def test_blast_radius_fails_for_a_section_without_its_provenance_line(self):
        self.write("plan.md", "# Plan\n\n## Blast radius\n\n- Files: scripts/a.py\n")

        code, _, _ = self.run_check("blast-radius-section", f"added\t{FEATURE}/plan.md\n")

        self.assertEqual(1, code)

    def test_blast_radius_fails_for_a_modified_plan_whose_base_has_the_section(self):
        self.write("plan.md", "# Plan\n\nBlast radius removed.\n")

        code, _, err = self.run_check(
            "blast-radius-section", f"modified\t{FEATURE}/plan.md\n", base_plan="# Plan\n\n" + GOOD_SECTION
        )

        self.assertEqual(1, code)
        self.assertIn("blast-radius-plan", err)

    def test_blast_radius_passes_for_a_modified_older_plan_without_the_section(self):
        self.write("plan.md", "# Plan\n\nTypo fixed.\n")

        code, _, err = self.run_check(
            "blast-radius-section", f"modified\t{FEATURE}/plan.md\n", base_plan="# Plan\n\nTypo.\n"
        )

        self.assertEqual(0, code, err)

    def test_blast_radius_passes_for_a_modified_plan_with_a_good_section(self):
        self.write("plan.md", "# Plan\n\nMore.\n\n" + GOOD_SECTION)

        code, _, err = self.run_check(
            "blast-radius-section", f"modified\t{FEATURE}/plan.md\n", base_plan="# Plan\n\n" + GOOD_SECTION
        )

        self.assertEqual(0, code, err)

    def test_blast_radius_ignores_other_files(self):
        code, _, _ = self.run_check("blast-radius-section", f"added\t{FEATURE}/spec.md\n")

        self.assertEqual(0, code)


if __name__ == "__main__":
    unittest.main()
