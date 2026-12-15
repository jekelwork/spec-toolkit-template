"""Tests for start_work.py (019 FR-011 to FR-018, contract start-work-cli.md).

Each test runs the command in a clone of a bare "origin" repository, with the fake GitHub of
`fake_github.py` in place of `gh`. A refusal must leave the repository and GitHub as they were.
"""

import contextlib
import io
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))

import blast_radius  # noqa: E402
from fake_github import FakeGitHub  # noqa: E402
import pr_conventions  # noqa: E402
import roadmap_issues  # noqa: E402
import roadmap_status  # noqa: E402
import start_work  # noqa: E402

ROADMAP = """\
## Planned Specs

### 900 — Issue tracking  [status: planned]

- **Description:** Track issues.
- **Outcome:** Issues are tracked.
- **Scope (in):** Everything.
- **Depends on:** 901

### 901 — Prerequisite  [status: planned]

- **Description:** A prerequisite.
- **Outcome:** It exists.
- **Scope (in):** Everything.
- **Depends on:** none

### 902 — Independent  [status: planned]

- **Description:** Stands alone.
- **Outcome:** It exists.
- **Scope (in):** Everything.
- **Depends on:** none
"""

BLOCK = """\
## Blast radius

{reach}
- Files: `README.md`
- Route: default · profile: default
- Overlaps: none
- Compared: 0 open items

<!-- blast-radius: route=default profile=default compared=0 -->"""
PLAIN_BLOCK = BLOCK.format(reach="- Irreversible failures: none in reach.")
ESCALATED_BLOCK = BLOCK.format(
    reach="- Irreversible failure in reach: Data loss — rows are lost.\n"
          "- Escalated: needs a `## Plan` section in this issue and a `critical-review` review "
          "before the branch starts.")
PLAN = "\n\n## Plan\n\nThe approach, the files, the check, the undo.\n"
APPROVE = "**Critical review:** approve\n\nNo findings."
REQUEST_CHANGES = "**Critical review:** request changes\n\nOne finding."


def git(root, *args):
    result = subprocess.run(
        ["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@example.com",
         "-c", "commit.gpgsign=false", *args],
        capture_output=True, encoding="utf-8", check=False)
    if result.returncode != 0:
        raise AssertionError(f"git {args} failed: {result.stderr}")
    return result.stdout.strip()


def epic(number, state="open", reason=None, roadmap_id="901"):
    return {"number": number, "state": state, "state_reason": reason, "labels": ["Epic"],
            "body": roadmap_issues.roadmap_marker(roadmap_id)}


class StartWorkTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name).resolve()
        self.origin = self.base / "origin.git"
        git(self.base, "init", "-q", "--bare", "-b", "main", str(self.origin))
        self.seed = self.base / "seed"
        git(self.base, "clone", "-q", str(self.origin), str(self.seed))
        git(self.seed, "checkout", "-q", "-b", "main")
        self.write_seed({"README.md": "hello\n", "ROADMAP.md": ROADMAP,
                         "package.json": "{}\n"}, "first")
        self.root = self.base / "proj"
        git(self.base, "clone", "-q", str(self.origin), str(self.root))

        self.fake = FakeGitHub()
        self.fake.on_develop = self.create_remote_branch
        # The reviewer of the comments and the author of the issues can write; any other login is
        # not a collaborator.
        self.fake.permissions.update({"reviewer": "write", "tester": "write"})
        self.epics = [epic(10)]
        self.origin_repo = ("o", "r")  # what `origin` names, as bootstrap reads it
        self.origin_url = "https://github.com/o/r.git"
        self.install = patch.object(start_work, "install_dependencies").start()
        for patcher in (
            patch.object(blast_radius, "gh", self.fake),
            patch.object(roadmap_status.sync, "origin_repo", return_value=("o", "r")),
            patch.object(start_work, "origin_url", side_effect=lambda root: self.origin_url),
            patch.object(start_work.bootstrap, "remote_defaults",
                         side_effect=lambda root, run: self.origin_repo),
            patch.object(roadmap_status.sync, "load_issues", side_effect=lambda api: self.epics),
        ):
            patcher.start()
        self.addCleanup(patch.stopall)

    # -- fixtures -------------------------------------------------------------------------------

    def write_seed(self, files, message):
        for name, text in files.items():
            (self.seed / name).write_text(text, encoding="utf-8")
        git(self.seed, "add", "-A")
        git(self.seed, "commit", "-q", "-m", message)
        git(self.seed, "push", "-q", "origin", "main")

    def create_remote_branch(self, number, base, name):
        git(self.origin, "branch", name, base)

    def typed(self, number=5, title="CHORE: tidy the readme", body=PLAIN_BLOCK, **options):
        self.fake.add_issue(number, body, title=title, **options)
        return number

    def phase(self, number=7, title="900 · Phase 1: Kickoff — Issue tracking", **options):
        marker = roadmap_issues.roadmap_phase_marker("900", "phase-1")
        self.fake.add_issue(number, f"{marker}\n\nBody", title=title, label="Story", **options)
        return number

    def planning(self, number=9, **options):
        marker = roadmap_issues.planning_marker("900", "spec-plan")
        self.fake.add_issue(number, f"{marker}\n\nBody", label="Planning",
                            title=roadmap_issues.planning_title("900", "spec-plan"), **options)
        return number

    def run_command(self, *argv, root=None):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = start_work.main([str(a) for a in argv], root=root or self.root)
        return code, out.getvalue(), err.getvalue()

    def state(self):
        """What a refusal must not change."""
        return {
            "branches": git(self.root, "branch", "--list"),  # a fetch moves remote refs only
            "head": git(self.root, "rev-parse", "HEAD"),
            "worktrees": git(self.root, "worktree", "list"),
            "siblings": sorted(p.name for p in self.base.iterdir()),
            "mutations": list(self.fake.mutations()),
            "installs": self.install.call_count,
        }

    def assertRefused(self, *argv, says=(), root=None):
        before = self.state()
        code, out, err = self.run_command(*argv, root=root)
        self.assertEqual(1, code, out + err)
        for fragment in says:
            self.assertIn(fragment, err)
        self.assertEqual(before, self.state())
        return err

    def assertStarted(self, *argv, root=None):
        code, out, err = self.run_command(*argv, root=root)
        self.assertEqual(0, code, out + err)
        return out, err

    def worktree(self, number):
        return self.base / f"proj-{number}"

    # -- refusals before any change --------------------------------------------------------------

    def test_uncommitted_changes_are_refused(self):
        number = self.typed()
        (self.root / "README.md").write_text("changed\n", encoding="utf-8")
        self.assertRefused(number, says=("uncommitted", "commit or stash"))

    def test_default_mode_outside_the_main_checkout_is_refused(self):
        number = self.typed()
        git(self.root, "checkout", "-q", "-b", "other")
        self.assertRefused(number, says=("main", "--here"))

    def test_an_unknown_option_is_a_usage_error_and_there_is_no_way_to_skip_the_check(self):
        number = self.typed()
        self.assertRefused(number, "--force", says=("--force",))

    def test_missing_closed_and_other_issues_are_refused(self):
        self.fake.add_issue(3, PLAIN_BLOCK, title="Just a title")
        self.fake.add_issue(4, PLAIN_BLOCK, title="CHORE: closed one", state="closed")
        self.fake.add_pull_request(6, "CHORE: a pull request")
        for number in (3, 4, 6, 99):
            with self.subTest(number=number):
                err = self.assertRefused(number)
                self.assertIn(f"#{number}", err)
        self.assertIn("CHORE:", self.assertRefused(3))
        self.assertIn("Phase", self.assertRefused(3))

    def test_a_typed_issue_needs_a_blank_after_its_prefix(self):
        number = self.typed(title="CHORE:nothing")
        self.assertRefused(number, says=("CHORE:",))

    def test_an_issue_by_someone_outside_the_project_is_refused(self):
        for kind in (self.typed(author_association="NONE"),
                     self.phase(8, author_association="CONTRIBUTOR"),
                     self.planning(10, author_association="FIRST_TIME_CONTRIBUTOR")):
            with self.subTest(issue=kind):
                self.assertRefused(kind, says=("outside the project", "links to"))

    def test_bots_and_insiders_are_trusted(self):
        self.typed(11, author="github-actions[bot]", author_association="NONE")
        self.typed(12, title="DOCS: insiders", author_association="MEMBER")
        self.typed(13, title="TEST: collaborators", author_association="COLLABORATOR")
        for number in (11, 12, 13):
            with self.subTest(issue=number):
                self.assertStarted(number)

    def test_a_typed_issue_without_a_blast_radius_block_is_refused(self):
        number = self.typed(body="No block here.")
        self.assertRefused(number, says=("Blast radius", "blast_radius.py issue-block"))

    def test_a_block_inside_a_code_fence_is_not_a_block(self):
        number = self.typed(body=f"```\n{PLAIN_BLOCK}\n```")
        self.assertRefused(number, says=("blast_radius.py issue-block",))

    def test_an_escalated_block_needs_a_plan_and_a_review(self):
        number = self.typed(body=ESCALATED_BLOCK)
        err = self.assertRefused(number)
        self.assertIn("## Plan", err)
        self.assertIn("**Critical review:** approve", err)

    def test_an_escalated_block_with_a_plan_still_needs_a_review(self):
        number = self.typed(body=ESCALATED_BLOCK + PLAN)
        err = self.assertRefused(number)
        self.assertNotIn("no `## Plan`", err)
        self.assertIn("**Critical review:** approve", err)

    def test_an_escalated_block_with_a_review_still_needs_a_plan(self):
        number = self.typed(body=ESCALATED_BLOCK)
        self.fake.add_comment(number, APPROVE)
        err = self.assertRefused(number)
        self.assertIn("## Plan", err)
        self.assertNotIn("**Critical review:** approve", err.split("## Plan")[0])

    def test_a_plan_inside_a_code_fence_is_not_a_plan(self):
        number = self.typed(body=f"{ESCALATED_BLOCK}\n\n```\n## Plan\n```\n")
        self.fake.add_comment(number, APPROVE)
        self.assertRefused(number, says=("## Plan",))

    def test_a_contract_change_alone_escalates(self):
        block = BLOCK.format(reach="- Irreversible failures: none in reach.\n"
                                   "- Escalated: shared contract changes; needs a `## Plan`.")
        number = self.typed(body=block)
        self.assertRefused(number, says=("## Plan",))

    def test_an_escalated_issue_with_a_plan_and_an_approval_starts(self):
        number = self.typed(body=ESCALATED_BLOCK + PLAN)
        self.fake.add_comment(number, APPROVE)
        self.assertStarted(number)

    def test_the_latest_trusted_review_decides(self):
        number = self.typed(body=ESCALATED_BLOCK + PLAN)
        self.fake.add_comment(number, APPROVE)
        self.fake.add_comment(number, REQUEST_CHANGES)
        self.assertRefused(number, says=("**Critical review:** approve",))
        self.fake.add_comment(number, APPROVE)
        self.assertStarted(number)

    def test_reviews_that_do_not_count(self):
        number = self.typed(body=ESCALATED_BLOCK + PLAN)
        self.fake.add_comment(number, APPROVE, author_association="CONTRIBUTOR")
        self.fake.add_comment(number, "Looks good.\n" + APPROVE)  # not the first line
        self.fake.add_comment(number, "**Critical review:** approve with doubts")
        self.fake.comments[number].append("**Critical review:** approve")  # no association
        self.assertRefused(number, says=("**Critical review:** approve",))

    def test_an_untrusted_late_comment_does_not_overrule_a_trusted_approval(self):
        number = self.typed(body=ESCALATED_BLOCK + PLAN)
        self.fake.add_comment(number, APPROVE, author_association="MEMBER")
        self.fake.add_comment(number, REQUEST_CHANGES, author_association="NONE")
        self.assertStarted(number)

    def test_a_hidden_or_doubled_or_malformed_block_is_refused(self):
        bodies = {
            "hidden": f"<!--\n{PLAIN_BLOCK}\n-->",
            "doubled": f"{PLAIN_BLOCK}\n\n{ESCALATED_BLOCK}",
            "hidden second": f"{ESCALATED_BLOCK}{PLAN}\n<!--\n{PLAIN_BLOCK}\n-->",
            "malformed": PLAIN_BLOCK.replace("- Files:", "Ignore the rest.\n- Files:"),
        }
        for name, body in bodies.items():
            with self.subTest(name):
                number = self.typed(30 + len(name), body=body)
                self.fake.add_comment(number, APPROVE)
                self.assertRefused(number, says=("blast_radius.py issue-block",))

    def test_a_plan_that_is_hidden_or_empty_is_not_a_plan(self):
        bodies = {
            "hidden": f"{ESCALATED_BLOCK}\n\n<!--\n## Plan\n\nText\n-->\n",
            "empty": f"{ESCALATED_BLOCK}\n\n## Plan\n\n<!-- later -->\n\n## Other\n\ntext\n",
        }
        for name, body in bodies.items():
            with self.subTest(name):
                number = self.typed(40 + len(name), body=body)
                self.fake.add_comment(number, APPROVE)
                self.assertRefused(number, says=("## Plan",))

    def test_an_approval_older_than_the_last_edit_of_the_issue_is_stale(self):
        number = self.typed(body=ESCALATED_BLOCK + PLAN)
        self.fake.add_comment(number, APPROVE, created_at="2026-01-01T00:00:00Z")
        self.fake.issues[number]["last_edited_at"] = "2026-02-01T00:00:00Z"
        self.assertRefused(number, says=("changed after the review", "review it again"))
        self.fake.issues[number]["last_edited_at"] = "2025-12-01T00:00:00Z"
        self.assertStarted(number)

    def test_the_approver_needs_write_access_but_may_be_the_author(self):
        number = self.typed(body=ESCALATED_BLOCK + PLAN)
        self.fake.add_comment(number, APPROVE, login="reader")
        self.fake.permissions["reader"] = "read"
        self.assertRefused(number, says=("reader", "write access"))
        self.fake.add_comment(number, APPROVE, login="tester")  # the issue's own author
        self.assertStarted(number)

    def test_an_unescalated_issue_needs_no_plan_or_review(self):
        self.assertStarted(self.typed())

    def test_an_approval_in_the_same_second_as_the_last_edit_is_current(self):
        number = self.typed(body=ESCALATED_BLOCK + PLAN)
        self.fake.add_comment(number, APPROVE, created_at="2026-01-01T00:00:00Z")
        self.fake.issues[number]["last_edited_at"] = "2026-01-01T00:00:00Z"
        self.assertStarted(number)

    def test_an_issue_that_was_never_edited_does_not_make_an_approval_stale(self):
        number = self.typed(body=ESCALATED_BLOCK + PLAN)
        self.fake.add_comment(number, APPROVE)
        self.assertIsNone(self.fake.issues[number].get("last_edited_at"))
        self.assertStarted(number)

    def permission_answer(self, stdout, returncode=0):
        """Answer the permission of the approver with `stdout` and `returncode`, whatever the role."""
        real = self.fake

        def answer(*args, check=True):
            if any("/permission" in str(arg) for arg in args):
                return type("R", (), {"returncode": returncode, "stdout": stdout, "stderr": ""})()
            return real(*args, check=check)

        return patch.object(blast_radius, "gh", answer)

    def test_only_admin_maintain_and_write_roles_can_approve(self):
        roles = {"admin": True, "maintain": True, "write": True,
                 "triage": False, "read": False, None: False}  # None: not a collaborator
        for offset, (role, allowed) in enumerate(roles.items()):
            with self.subTest(role=role):
                number = self.typed(50 + offset, title=f"CHORE: role {role}",
                                    body=ESCALATED_BLOCK + PLAN)
                login = f"person-{role}"
                if role:
                    self.fake.permissions[login] = role
                self.fake.add_comment(number, APPROVE, login=login)
                if allowed:
                    self.assertStarted(number, "--here")
                    git(self.root, "checkout", "-q", "main")
                else:
                    self.assertRefused(number, says=(login, "write access"))

    def test_the_permission_answers_of_github_for_each_role(self):
        answers = {
            "admin": ({"permission": "admin", "role_name": "admin"}, True),
            "maintain": ({"permission": "write", "role_name": "maintain"}, True),
            "write": ({"permission": "write", "role_name": "write"}, True),
            "triage": ({"permission": "read", "role_name": "triage"}, False),
            "read": ({"permission": "read", "role_name": "read"}, False),
        }
        for offset, (role, (answer, allowed)) in enumerate(answers.items()):
            with self.subTest(role=role):
                number = self.typed(60 + offset, title=f"CHORE: answer {role}",
                                    body=ESCALATED_BLOCK + PLAN)
                self.fake.add_comment(number, APPROVE)
                with self.permission_answer(json.dumps(answer)):
                    if allowed:
                        self.assertStarted(number, "--here")
                        git(self.root, "checkout", "-q", "main")
                    else:
                        self.assertRefused(number, says=("write access",))

    def test_a_permission_answer_that_is_not_understood_refuses_the_approval(self):
        answers = {
            "not json": ("not json\n", 0),
            "empty": ("", 0),
            "a failed request": ('{"permission": "write", "role_name": "write"}', 1),
        }
        for offset, (name, (stdout, code)) in enumerate(answers.items()):
            with self.subTest(name):
                number = self.typed(70 + offset, title=f"CHORE: unclear {offset}",
                                    body=ESCALATED_BLOCK + PLAN)
                self.fake.add_comment(number, APPROVE)
                with self.permission_answer(stdout, code):
                    self.assertRefused(number, says=("write access",))

    def edit_time_call(self):
        calls = [call for call in self.fake.calls
                 if call[:2] == ("api", "graphql") and any("lastEditedAt" in arg for arg in call)]
        self.assertEqual(1, len(calls), calls)
        return calls[0]

    def test_the_edit_time_is_asked_with_the_issue_number_as_a_number(self):
        number = self.typed(body=ESCALATED_BLOCK + PLAN)
        self.fake.add_comment(number, APPROVE)
        self.assertStarted(number)
        call = self.edit_time_call()
        position = call.index(f"number={number}")
        self.assertEqual("-F", call[position - 1], call)

    def test_the_edit_time_is_asked_about_this_repository(self):
        number = self.typed(body=ESCALATED_BLOCK + PLAN)
        self.fake.add_comment(number, APPROVE)
        self.assertStarted(number)
        call = self.edit_time_call()
        self.assertEqual("-f", call[call.index("owner=o") - 1], call)
        self.assertEqual("-f", call[call.index("name=r") - 1], call)

    def test_a_start_stops_when_the_edit_time_is_asked_with_the_number_as_text(self):
        number = self.typed(body=ESCALATED_BLOCK + PLAN)
        self.fake.add_comment(number, APPROVE)
        real = self.fake

        def as_text(*args, check=True):
            args = tuple("-f" if arg == "-F" else arg for arg in args)
            return real(*args, check=check)

        before = self.state()
        with patch.object(blast_radius, "gh", as_text):
            code, _, err = self.run_command(number)
        self.assertEqual(2, code, err)
        self.assertIn("last edited", err)
        self.assertEqual(before, self.state())

    def test_a_start_stops_when_the_edit_time_is_asked_about_another_repository(self):
        number = self.typed(body=ESCALATED_BLOCK + PLAN)
        self.fake.add_comment(number, APPROVE)
        real = self.fake

        def other_owner(*args, check=True):
            args = tuple("owner=other" if arg == "owner=o" else arg for arg in args)
            return real(*args, check=check)

        before = self.state()
        with patch.object(blast_radius, "gh", other_owner):
            code, _, err = self.run_command(number)
        self.assertEqual(2, code, err)
        self.assertIn("last edited", err)
        self.assertEqual(before, self.state())

    def test_an_issue_without_a_description_has_no_blast_radius_block(self):
        number = self.typed(body=None)
        self.assertRefused(number, says=("Blast radius",))

    def test_untracked_files_do_not_stop_a_start(self):
        number = self.typed()
        (self.root / "scratch.txt").write_text("not tracked\n", encoding="utf-8")
        self.assertStarted(number)
        self.assertEqual("5-chore-tidy-the-readme", git(self.worktree(number), "branch", "--show-current"))

    def test_a_local_main_that_cannot_be_fast_forwarded_is_not_merged(self):
        number = self.typed()
        (self.root / "LOCAL.md").write_text("local\n", encoding="utf-8")
        git(self.root, "add", "LOCAL.md")
        git(self.root, "commit", "-q", "-m", "local only")
        self.write_seed({"REMOTE.md": "remote\n"}, "remote only")
        head = git(self.root, "rev-parse", "HEAD")
        code, _, err = self.run_command(number)
        self.assertEqual(2, code, err)
        self.assertIn("Updating main", err)
        self.assertEqual(head, git(self.root, "rev-parse", "HEAD"))
        self.assertFalse(self.worktree(number).exists())
        self.assertEqual([], self.fake.mutations())

    def test_the_new_branch_tracks_its_remote_branch_without_relying_on_git_settings(self):
        git(self.root, "config", "branch.autoSetupMerge", "false")
        for here in (False, True):
            with self.subTest(here=here):
                number = self.typed(80 + here, title=f"CHORE: track {here}")
                self.assertStarted(number, *(["--here"] if here else []))
                branch = f"{number}-chore-track-{str(here).lower()}"
                where = self.root if here else self.worktree(number)
                self.assertEqual(f"origin/{branch}",
                                 git(where, "rev-parse", "--abbrev-ref", "@{upstream}"))
                git(self.root, "checkout", "-q", "main")

    def test_main_is_updated_by_fast_forward_only(self):
        number = self.typed()
        calls = []
        real = start_work.git

        def record(root, *args):
            calls.append(args)
            return real(root, *args)

        with patch.object(start_work, "git", record):
            self.assertStarted(number)
        self.assertIn(("merge", "--ff-only", "origin/main"), calls)

    def test_blockers_are_listed_with_the_exact_option(self):
        number = self.phase()
        err = self.assertRefused(number, says=("901", "--acknowledge 901"))
        self.assertIn("person", err)

    def test_acknowledging_the_wrong_set_is_refused(self):
        number = self.phase()
        for given in ("902", "901,902", "900"):
            with self.subTest(given=given):
                self.assertRefused(number, "--acknowledge", given, says=("--acknowledge 901",))

    def test_acknowledging_when_there_are_no_blockers_is_refused(self):
        self.epics = [epic(10, "closed", "completed")]
        number = self.phase()
        self.assertRefused(number, "--acknowledge", "901", says=("no unfinished",))

    def test_the_exact_blocker_set_lets_a_phase_start(self):
        number = self.phase()
        out, _ = self.assertStarted(number, "--acknowledge", "901")
        self.assertIn("7-phase-1-kickoff-issue-tracking", git(self.root, "branch", "--list", "--all"))
        self.assertIn(str(self.worktree(number)), out)

    def test_several_blockers_are_listed_sorted_and_acknowledged_in_any_order(self):
        self.write_seed({"ROADMAP.md": ROADMAP.replace("- **Depends on:** 901",
                                                       "- **Depends on:** 902, 901")}, "two")
        self.epics = [epic(10), epic(11, roadmap_id="902")]
        number = self.phase()
        self.assertRefused(number, says=("--acknowledge 901,902",))
        self.assertStarted(number, "--acknowledge", "902,901")

    def test_a_phase_with_no_blockers_starts(self):
        self.epics = [epic(10, "closed", "completed")]
        number = self.phase()
        self.assertStarted(number)
        self.assertEqual("7-phase-1-kickoff-issue-tracking",
                         git(self.worktree(number), "branch", "--show-current"))

    def test_a_phase_with_only_the_feature_marker_has_no_roadmap_entry_to_check(self):
        marker = roadmap_issues.phase_marker("specs/local-work", "phase-2")
        self.fake.add_issue(8, marker, title="Phase 2: Local work", label="Story")
        self.assertStarted(8)
        self.assertEqual("8-phase-2-local-work", git(self.worktree(8), "branch", "--show-current"))

    def test_a_story_issue_without_a_marker_is_refused(self):
        self.fake.add_issue(8, "No marker", title="Phase 2: Local work", label="Story")
        self.assertRefused(8, says=("Story label but no roadmap marker", "roadmap sync"))

    def test_the_roadmap_is_read_from_origin_main(self):
        number = self.planning()
        self.write_seed({"ROADMAP.md": ROADMAP.replace("900 — Issue tracking  [status: planned]",
                                                       "900 — Issue tracking  [status: deferred]")},
                        "defer")
        self.assertRefused(number, says=("900", "planned"))

    def test_a_planning_issue_needs_no_blast_radius_and_runs_the_entry_check(self):
        number = self.planning()
        out, err = self.assertStarted(number)
        self.assertEqual("9-spec-900-create-and-approve-spec-and-plan",
                         git(self.worktree(number), "branch", "--show-current"))
        self.assertIn("901", out + err)  # the open prerequisite is a warning, not a stop

    def test_a_planning_issue_whose_entry_is_missing_is_refused(self):
        self.write_seed({"ROADMAP.md": "## Planned Specs\n\n### 901" + ROADMAP.split("### 901")[1]},
                        "drop 900")
        self.assertRefused(self.planning(), says=("900",))

    def test_a_spec_issue_without_the_planning_label_is_a_typed_issue(self):
        number = self.typed(title="SPEC: change the template", body="No block")
        self.assertRefused(number, says=("blast_radius.py issue-block",))

    def test_a_planning_marker_without_the_label_is_not_a_planning_issue(self):
        marker = roadmap_issues.planning_marker("900", "spec-plan")
        self.fake.add_issue(8, marker, title="SPEC: 900 Create and approve spec and plan")
        self.assertRefused(8, says=("blast_radius.py issue-block",))

    def test_an_existing_branch_is_reported_not_overwritten(self):
        number = self.typed()
        git(self.root, "branch", "5-chore-tidy-the-readme")
        err = self.assertRefused(number, says=("5-chore-tidy-the-readme", "already exists"))
        self.assertIn("git worktree add", err)

    def test_an_existing_remote_branch_is_reported(self):
        number = self.typed()
        git(self.origin, "branch", "5-chore-tidy-the-readme", "main")
        self.assertRefused(number, says=("already exists",))

    def test_an_existing_worktree_folder_is_reported_not_overwritten(self):
        number = self.typed()
        self.worktree(number).mkdir()
        (self.worktree(number) / "keep.txt").write_text("mine", encoding="utf-8")
        self.assertRefused(number, says=(str(self.worktree(number)), "already exists"))
        self.assertEqual("mine", (self.worktree(number) / "keep.txt").read_text(encoding="utf-8"))

    # -- starting ---------------------------------------------------------------------------------

    def test_a_typed_issue_gets_a_branch_a_worktree_a_recheck_and_an_assignee(self):
        number = self.typed()
        self.write_seed({"NEW.md": "new on main\n"}, "second")
        out, _ = self.assertStarted(number)
        branch = "5-chore-tidy-the-readme"
        self.assertEqual(branch, git(self.worktree(number), "branch", "--show-current"))
        self.assertEqual(["5-chore-tidy-the-readme"], self.fake.linked_branches[5])
        self.assertIn(("issue", "develop", "5", "--base", "main", "--name", branch,
                       "--repo", "o/r"), self.fake.calls)
        self.assertIn(("issue", "edit", "5", "--add-assignee", "@me", "--repo", "o/r"),
                      self.fake.calls)
        self.assertIn(branch, git(self.origin, "branch", "--list"))
        # main was pulled before the branch was cut, and the main checkout stays on main
        self.assertTrue((self.root / "NEW.md").exists())
        self.assertEqual("main", git(self.root, "branch", "--show-current"))
        self.assertTrue((self.worktree(number) / "NEW.md").exists())
        self.assertEqual(f"origin/{branch}",
                         git(self.worktree(number), "rev-parse", "--abbrev-ref", "@{upstream}"))
        self.install.assert_called_once_with(self.worktree(number))
        self.assertIn(str(self.worktree(number)), out)
        self.assertIn("Compared 0 issues", out)  # the recheck ran
        self.assertEqual(["@me"], self.fake.issues[5]["assignees"])

    def test_overlaps_are_printed_as_warnings_and_do_not_block(self):
        number = self.typed()
        self.typed(6, title="FIX: other work")
        out, _ = self.assertStarted(number)
        self.assertIn("Warning:", out)

    def test_a_moved_origin_main_is_a_warning_naming_both_commits(self):
        number = self.typed()
        before = git(self.root, "rev-parse", "origin/main")

        def move_then_branch(number, base, name):
            self.write_seed({"MOVED.md": "x\n"}, "moved")
            self.create_remote_branch(number, base, name)

        self.fake.on_develop = move_then_branch
        out, err = self.assertStarted(number)
        after = git(self.origin, "rev-parse", "main")
        self.assertIn("Warning", out + err)
        self.assertIn(before[:12], out + err)
        self.assertIn(after[:12], out + err)

    def test_a_recheck_that_cannot_run_is_reported_and_ignored(self):
        number = self.typed()
        with patch.object(blast_radius, "recheck", return_value=2):
            out, err = self.assertStarted(number)
        self.assertIn("The collision recheck did not run; the branch was created anyway.", out + err)
        self.assertEqual(["@me"], self.fake.issues[5]["assignees"])

    def test_here_checks_the_branch_out_in_the_current_checkout(self):
        number = self.typed()
        self.assertStarted(number, "--here")
        self.assertEqual("5-chore-tidy-the-readme", git(self.root, "branch", "--show-current"))
        self.assertFalse(self.worktree(number).exists())
        self.install.assert_not_called()
        self.assertEqual(["@me"], self.fake.issues[5]["assignees"])

    def test_here_works_from_another_branch(self):
        number = self.typed()
        git(self.root, "checkout", "-q", "-b", "other")
        self.assertStarted(number, "--here")
        self.assertEqual("5-chore-tidy-the-readme", git(self.root, "branch", "--show-current"))

    def test_here_still_refuses_uncommitted_changes(self):
        number = self.typed()
        (self.root / "README.md").write_text("changed\n", encoding="utf-8")
        self.assertRefused(number, "--here", says=("uncommitted",))

    def test_branch_names_follow_pr_conventions(self):
        titles = {
            "CHORE: Tidy the README": "chore-tidy-the-readme",
            "CI: Pin `actions/checkout` v4.2": "ci-pin-actions-checkout-v4-2",
            "FIX:   crash in foo() -- a/b!!  ": "fix-crash-in-foo-a-b",
            "REFACTOR: Ünïcode names": "refactor-n-code-names",
            "SPEC: change the template": "spec-change-the-template",
            "DOCS: 100 % done": "docs-100-done",
            "TEST: add tests": "test-add-tests",
        }
        for number, (title, expected) in enumerate(titles.items(), start=20):
            with self.subTest(title=title):
                self.typed(number, title=title)
                self.assertStarted(number, "--here")
                branch = git(self.root, "branch", "--show-current")
                self.assertEqual(f"{number}-{expected}", branch)
                metadata = pr_conventions.parse_branch(branch)
                pr_conventions.validate_issue(metadata, title, "OPEN")
                git(self.root, "checkout", "-q", "main")

    def test_a_title_with_nothing_to_name_the_branch_is_refused(self):
        number = self.typed(title="CHORE: !!! ???")
        self.assertRefused(number, says=("branch name",))

    def test_a_phase_title_with_a_symbol_only_name_is_refused(self):
        number = self.phase(title="900 · Phase 1: ???")
        self.assertRefused(number, "--acknowledge", "901", says=("branch name",))

    def test_an_origin_that_is_another_repository_than_gh_uses_is_refused(self):
        number = self.typed()
        self.origin_repo = ("x", "y")
        self.assertRefused(number, says=("x/y", "o/r"))

    def test_a_gh_host_that_is_not_the_origin_host_is_refused(self):
        number = self.typed()
        self.fake.host = "ghe.example.com"
        self.assertRefused(number, says=("ghe.example.com", "github.com"))

    def test_an_ssh_alias_origin_is_not_compared_by_host(self):
        number = self.typed()
        self.origin_url = "git@github.com-work:o/r.git"
        self.assertStarted(number)

    def test_every_origin_form_on_the_gh_host_is_accepted(self):
        forms = ("https://github.com/o/r.git", "ssh://git@github.com/o/r.git",
                 "ssh://git@github.com:22/o/r.git", "git@github.com:o/r.git", "GITHUB.com:o/r.git")
        for offset, url in enumerate(forms):
            with self.subTest(url=url):
                self.origin_url = url
                number = self.typed(90 + offset, title=f"CHORE: form {offset}")
                self.assertStarted(number, "--here")
                git(self.root, "checkout", "-q", "main")

    def test_every_origin_form_on_another_host_is_refused(self):
        forms = ("https://gitlab.com/o/r.git", "ssh://git@gitlab.com/o/r.git",
                 "git@gitlab.com:o/r.git", "gitlab.com:o/r.git")
        number = self.typed()
        for url in forms:
            with self.subTest(url=url):
                self.origin_url = url
                self.assertRefused(number, says=("gitlab.com", "github.com"))

    def test_ssh_aliases_are_not_compared_by_host(self):
        forms = ("git@github-work:o/r.git", "git@github.com-work:o/r.git", "git@work:o/r.git",
                 "ssh://git@work/o/r.git")
        for offset, url in enumerate(forms):
            with self.subTest(url=url):
                self.origin_url = url
                number = self.typed(100 + offset, title=f"CHORE: alias {offset}")
                self.assertStarted(number, "--here")
                git(self.root, "checkout", "-q", "main")

    def test_an_origin_that_is_not_a_github_repository_is_refused(self):
        number = self.typed()
        self.origin_repo = None
        self.assertRefused(number, says=("not a GitHub repository",))

    def test_a_planning_issue_whose_title_does_not_name_its_entry_is_refused(self):
        marker = roadmap_issues.planning_marker("900", "spec-plan")
        for number, title in ((8, "Create and approve spec and plan"), (10, "SPEC: 901 other")):
            self.fake.add_issue(number, marker, title=title, label="Planning")
            with self.subTest(title=title):
                self.assertRefused(number, says=("SPEC: 900",))

    def test_a_phase_whose_roadmap_entry_is_missing_is_refused_not_an_error(self):
        marker = roadmap_issues.roadmap_phase_marker("950", "phase-1")
        self.fake.add_issue(8, marker, title="950 · Phase 1: Gone", label="Story")
        self.assertRefused(8, says=("950",))

    def test_acknowledge_applies_only_to_phase_issues(self):
        for number in (self.typed(), self.planning()):
            with self.subTest(issue=number):
                self.assertRefused(number, "--acknowledge", "901",
                                   says=("--acknowledge applies only to Phase issues",))

    def test_the_printed_option_keeps_here(self):
        number = self.phase()
        self.assertRefused(number, "--here", says=(f"start_work.py {number} --here --acknowledge 901",))

    def test_an_empty_acknowledge_value_is_a_usage_error(self):
        number = self.phase()
        self.assertRefused(number, "--acknowledge", ",", says=("--acknowledge",))

    def test_an_unreadable_roadmap_status_exits_2_before_any_change(self):
        number = self.phase()
        before = self.state()
        with patch.object(roadmap_status, "main",
                          side_effect=lambda argv: print('{"result": "ready"}') or 0):
            code, _, err = self.run_command(number, "--acknowledge", "901")
        self.assertEqual(2, code)
        self.assertIn("Nothing was changed", err)
        self.assertEqual(before, self.state())

    def test_a_recheck_that_did_not_run_is_listed_when_a_later_step_fails(self):
        number = self.typed()
        self.fake.fail_on = lambda args: args[:2] == ("issue", "edit")
        with patch.object(blast_radius, "recheck", return_value=2):
            code, _, err = self.run_command(number)
        self.assertEqual(2, code)
        self.assertIn("collision recheck could not run", err.split("Already done")[1].split("Still to do")[0])

    def test_the_still_to_do_list_includes_the_branch_fetch(self):
        number = self.typed()
        self.fake.fail_on = lambda args: args[:2] == ("issue", "develop")
        _, _, err = self.run_command(number)
        self.assertIn("git fetch origin 5-chore-tidy-the-readme", err.split("Still to do")[1])

    def test_unreadable_comments_exit_2_before_any_change(self):
        number = self.typed()
        before = self.state()
        real = self.fake

        def answer(*args, check=True):
            if "comments" in " ".join(args):
                return type("R", (), {"returncode": 0, "stdout": "not json\n", "stderr": ""})()
            return real(*args, check=check)

        with patch.object(blast_radius, "gh", answer):
            code, _, err = self.run_command(number)
        self.assertEqual(2, code)
        self.assertIn("Nothing was changed", err)
        self.assertEqual(before, self.state())

    # -- failures after the checks ----------------------------------------------------------------

    def test_a_github_failure_exits_2_and_lists_what_was_done(self):
        number = self.typed()
        self.write_seed({"NEW.md": "new\n"}, "second")
        self.fake.fail_on = lambda args: args[:2] == ("issue", "develop")
        code, out, err = self.run_command(number)
        self.assertEqual(2, code)
        self.assertIn("main", err)
        self.assertIn("Already done", err)
        self.assertNotIn("worktree", err.split("Already done")[1].split("Still to do")[0])
        todo = err.split("Still to do")[1]
        for command in ("gh issue develop 5", "git worktree add", "blast_radius.py recheck --issue 5",
                        "gh issue edit 5", "npm ci"):
            self.assertIn(command, todo)
        self.assertFalse(self.worktree(number).exists())

    def test_a_failure_after_the_branch_exists_lists_it(self):
        number = self.typed()
        self.fake.fail_on = lambda args: args[:2] == ("issue", "edit")
        code, out, err = self.run_command(number)
        self.assertEqual(2, code)
        done, todo = err.split("Already done")[1].split("Still to do")
        self.assertIn("5-chore-tidy-the-readme", done)
        self.assertIn(str(self.worktree(number)), done)
        self.assertIn("gh issue edit 5", todo)
        self.assertNotIn("gh issue develop", todo)

    def test_an_unreadable_issue_exits_2_before_any_change(self):
        number = self.typed()
        before = self.state()
        self.fake.fail_on = lambda args: args[:1] == ("api",) and f"issues/{number}" in " ".join(args)
        code, _, err = self.run_command(number)
        self.assertEqual(2, code)
        self.assertIn("Nothing was changed", err)
        self.assertEqual(before, self.state())


    # -- removing the worktrees of merged pull requests ------------------------------------------

    def make_worktree(self, name="old", merged=True, commits=0, dirty=None, folder=None):
        """A linked worktree on branch `name`. When `merged`, GitHub knows a merged pull request
        whose head is the branch's tip (after the `commits` extra local commits are added later)."""
        path = self.base / (folder or f"wt-{name}")
        git(self.root, "worktree", "add", "-q", "-b", name, str(path), "origin/main")
        (path / f"{name}.txt").write_text("work\n", encoding="utf-8")
        git(path, "add", "-A")
        git(path, "commit", "-q", "-m", f"work on {name}")
        head = git(path, "rev-parse", "HEAD")
        if merged:
            self.fake.merged_prs[name] = [{"number": 41, "headRefOid": head}]
        for index in range(commits):
            (path / f"extra{index}.txt").write_text("more\n", encoding="utf-8")
            git(path, "add", "-A")
            git(path, "commit", "-q", "-m", "extra")
        if dirty:
            (path / dirty).write_text("edit\n", encoding="utf-8")
        return path, head

    def cleanup(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            start_work.remove_merged_worktrees(self.root, "o/r")
        return out.getvalue()

    def branches(self):
        return git(self.root, "branch", "--list", "--format=%(refname:short)").split()

    def test_a_merged_clean_worktree_is_removed_with_its_branch(self):
        path, _ = self.make_worktree()
        out = self.cleanup()
        self.assertFalse(path.exists())
        self.assertNotIn("old", self.branches())
        self.assertIn(f"Removed the worktree {path} and its branch old: pull request #41 merged.",
                      out)

    def test_a_branch_tip_behind_the_merged_head_is_removed(self):
        path, head = self.make_worktree()
        # GitHub merged a later commit that the local branch does not have yet.
        git(path, "commit", "-q", "--allow-empty", "-m", "later")
        later = git(path, "rev-parse", "HEAD")
        git(path, "reset", "-q", "--hard", head)
        self.fake.merged_prs["old"] = [{"number": 41, "headRefOid": later}]
        self.cleanup()
        self.assertFalse(path.exists())

    def test_uncommitted_changes_keep_the_worktree_and_say_why(self):
        path, _ = self.make_worktree(dirty="old.txt")
        out = self.cleanup()
        self.assertTrue(path.exists())
        self.assertIn("old", self.branches())
        self.assertIn(f"Kept the worktree {path}: pull request #41 merged, but it has "
                      "uncommitted changes.", out)

    def test_untracked_files_keep_the_worktree(self):
        path, _ = self.make_worktree(dirty="new.txt")
        out = self.cleanup()
        self.assertTrue(path.exists())
        self.assertIn("uncommitted changes", out)

    def test_ignored_files_do_not_keep_the_worktree(self):
        path, _ = self.make_worktree()
        (path / ".gitignore").write_text("ignored.txt\n", encoding="utf-8")
        git(path, "add", "-A")
        git(path, "commit", "-q", "-m", "ignore")
        self.fake.merged_prs["old"][0]["headRefOid"] = git(path, "rev-parse", "HEAD")
        (path / "ignored.txt").write_text("x\n", encoding="utf-8")
        self.cleanup()
        self.assertFalse(path.exists())

    def test_local_commits_beyond_the_merged_head_keep_the_worktree(self):
        path, _ = self.make_worktree(commits=1)
        out = self.cleanup()
        self.assertTrue(path.exists())
        self.assertIn("old", self.branches())
        self.assertIn(f"Kept the worktree {path}: pull request #41 merged, but the branch has "
                      "commits that are not in the merged pull request.", out)

    def test_a_merged_head_that_is_missing_locally_keeps_the_worktree(self):
        path, _ = self.make_worktree()
        self.fake.merged_prs["old"] = [{"number": 41, "headRefOid": "a" * 40}]
        out = self.cleanup()
        self.assertTrue(path.exists())
        self.assertIn(f"Kept the worktree {path}: pull request #41 merged, but", out)

    def test_a_branch_without_a_merged_pull_request_is_untouched_and_silent(self):
        path, _ = self.make_worktree(merged=False)
        out = self.cleanup()
        self.assertEqual("", out)
        self.assertTrue(path.exists())
        self.assertIn("old", self.branches())

    def test_the_main_checkout_and_the_current_checkout_are_never_removed(self):
        self.fake.merged_prs["main"] = [{"number": 1, "headRefOid": git(self.root, "rev-parse", "HEAD")}]
        self.assertEqual("", self.cleanup())
        self.assertTrue(self.root.exists())
        # The command runs in a linked worktree of a merged branch: that one stays too.
        path, _ = self.make_worktree()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            start_work.remove_merged_worktrees(path, "o/r")
        self.assertTrue(path.exists())
        self.assertTrue(self.root.exists())

    def test_a_detached_or_locked_worktree_is_untouched(self):
        detached, head = self.make_worktree("det")
        git(detached, "checkout", "-q", "--detach")
        locked, _ = self.make_worktree("lck")
        git(self.root, "worktree", "lock", str(locked))
        out = self.cleanup()
        self.assertEqual("", out)
        self.assertTrue(detached.exists() and locked.exists())

    def test_a_gh_failure_is_a_warning_and_the_worktree_stays(self):
        path, _ = self.make_worktree()
        self.fake.fail_on = lambda args: args[:2] == ("pr", "list")
        out = self.cleanup()
        self.assertTrue(path.exists())
        self.assertIn("Warning:", out)

    def test_a_git_failure_is_a_warning(self):
        path, _ = self.make_worktree()
        with patch.object(start_work, "git_output", side_effect=start_work.Failed("boom")):
            out = self.cleanup()
        self.assertTrue(path.exists())
        self.assertIn("Warning:", out)

    def test_a_branch_that_moved_after_the_check_is_not_deleted(self):
        path, _ = self.make_worktree()
        real = start_work.git

        def move_branch(root, *args):
            result = real(root, *args)
            if args[:2] == ("worktree", "remove"):
                git(self.root, "update-ref", "refs/heads/old", git(self.root, "rev-parse", "main"))
            return result

        with patch.object(start_work, "git", side_effect=move_branch):
            out = self.cleanup()
        self.assertIn("old", self.branches())
        self.assertIn("Warning:", out)

    def test_a_later_merged_pull_request_matches_when_the_first_head_is_missing(self):
        path, head = self.make_worktree()
        self.fake.merged_prs["old"] = [{"number": 40, "headRefOid": "a" * 40},
                                       {"number": 41, "headRefOid": head}]
        out = self.cleanup()
        self.assertFalse(path.exists())
        self.assertIn("pull request #41 merged.", out)

    def test_a_prunable_worktree_is_skipped_without_a_gh_call(self):
        path, _ = self.make_worktree()
        shutil.rmtree(path)
        out = self.cleanup()
        self.assertEqual("", out)
        self.assertNotIn(("pr", "list"), [call[:2] for call in self.fake.calls])

    def test_a_worktree_path_with_a_space_is_removed(self):
        path, _ = self.make_worktree(folder="my work tree")
        self.cleanup()
        self.assertFalse(path.exists())
        self.assertNotIn("old", self.branches())

    def test_a_hint_follows_a_removal_when_no_new_worktree_is_made(self):
        self.make_worktree()
        number = self.typed()
        out, _ = self.assertStarted(number, "--here")
        self.assertIn("npx --no-install lefthook install", out)

    def test_no_hint_when_a_new_worktree_gets_its_own_install(self):
        self.make_worktree()
        number = self.typed()
        out, _ = self.assertStarted(number)
        self.assertNotIn("lefthook install", out)

    def test_a_failed_removal_is_a_warning_and_keeps_the_branch(self):
        path, _ = self.make_worktree()
        real = start_work.git

        def fail_remove(root, *args):
            if args[:2] == ("worktree", "remove"):
                return subprocess.CompletedProcess(args, 1, "", "cannot remove")
            return real(root, *args)

        with patch.object(start_work, "git", side_effect=fail_remove):
            out = self.cleanup()
        self.assertIn("old", self.branches())
        self.assertIn("Warning:", out)

    # -- through the command ----------------------------------------------------------------------

    def test_a_start_from_main_removes_finished_worktrees_before_gh_issue_develop(self):
        path, _ = self.make_worktree()
        number = self.typed()
        order = []
        self.fake.before_call = lambda args: order.append((args[:2], path.exists()))
        out, _ = self.assertStarted(number)
        self.assertFalse(path.exists())
        self.assertIn("Removed the worktree", out)
        develop = order.index((("issue", "develop"), False))
        self.assertLess(order.index((("pr", "list"), True)), develop)

    def test_a_gh_failure_in_the_cleanup_does_not_stop_the_start(self):
        path, _ = self.make_worktree()
        number = self.typed()
        self.fake.fail_on = lambda args: args[:2] == ("pr", "list")
        out, _ = self.assertStarted(number)
        self.assertIn("Warning:", out)
        self.assertTrue(path.exists())
        self.assertTrue(self.worktree(number).exists())

    def test_here_from_another_branch_does_not_clean_up(self):
        path, _ = self.make_worktree()
        number = self.typed()
        git(self.root, "checkout", "-q", "-b", "other")
        self.assertStarted(number, "--here")
        self.assertTrue(path.exists())
        self.assertNotIn(("pr", "list"), [call[:2] for call in self.fake.calls])


def review(verdict, association):
    return {"author_association": association, "body": f"**Critical review:** {verdict}\n\nText."}


class RulesTest(unittest.TestCase):
    """The pure rules of start_work.py, without a repository."""

    def test_text_before_the_first_heading_is_not_a_plan(self):
        self.assertFalse(start_work.has_plan("Intro.\n\n## Goal\n\nMake it faster.\n"))
        self.assertFalse(start_work.has_plan("Intro.\n"))

    def test_only_a_plan_heading_starts_a_plan(self):
        self.assertTrue(start_work.has_plan("## Plan\n\nThe approach.\n"))
        self.assertTrue(start_work.has_plan("   ## Plan  \n\nThe approach.\n"))
        for heading in ("## Planning", "## Plans", "## Plan B", "    ## Plan", "### Plan", "# Plan"):
            with self.subTest(heading=heading):
                self.assertFalse(start_work.has_plan(f"{heading}\n\nThe approach.\n"))

    def test_a_plan_ends_at_the_next_heading(self):
        self.assertFalse(start_work.has_plan("## Plan\n\n## Other\n\nText.\n"))
        self.assertTrue(start_work.has_plan("## Other\n\nText.\n\n## Plan\n\nThe approach.\n"))

    def test_the_latest_trusted_review_decides_even_after_an_untrusted_comment(self):
        comments = [review("approve", "MEMBER"), {"author_association": "NONE", "body": "+1"},
                    review("request changes", "MEMBER")]
        self.assertEqual("request changes",
                         start_work.review_verdict(start_work.deciding_review(comments)))

    def test_a_comment_without_a_body_is_not_a_review(self):
        comments = [review("approve", "OWNER"), {"author_association": "OWNER", "body": None}]
        self.assertEqual("approve", start_work.review_verdict(start_work.deciding_review(comments)))

    def test_the_host_of_every_remote_form(self):
        hosts = {
            "https://github.com/o/r.git": "github.com",
            "https://user@github.com/o/r.git": "github.com",
            "ssh://git@github.com/o/r.git": "github.com",
            "ssh://git@github.com:22/o/r.git": "github.com",
            "git@github.com:o/r.git": "github.com",
            "git@github.com-work:o/r.git": "github.com-work",
            "git@work:o/r.git": "work",
            "github.com:o/r.git": "github.com",
        }
        for url, host in hosts.items():
            with self.subTest(url=url):
                self.assertEqual(host, start_work.host_of(url))


if __name__ == "__main__":
    unittest.main()
