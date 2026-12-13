"""Tests for pr_blast_radius.py, the pull request blast radius report.

Every `gh` call is answered by `fake_github.FakeGitHub`; nothing reaches the network.
"""

import ast
import contextlib
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))

import blast_radius  # noqa: E402
from blast_radius import BlastConfig, Failure  # noqa: E402
from fake_github import FakeGitHub, is_mutating  # noqa: E402
import pr_blast_radius  # noqa: E402
import roadmap_issues  # noqa: E402
from pr_blast_radius import ChangedFile, FileList  # noqa: E402

SCRIPTS = Path(__file__).resolve().parent
ROOT = SCRIPTS.parent


def hunk(*lines):
    """A patch as the files API returns it: the lines joined by line feeds."""
    return "\n".join(lines)


# -- diff parsing (T003) ------------------------------------------------------------------------


class DiffParsingTest(unittest.TestCase):
    def ranges(self, *lines):
        return pr_blast_radius.old_side_ranges(hunk(*lines))

    def test_a_run_of_removed_lines_is_an_old_side_range(self):
        ranges = self.ranges("@@ -10,5 +10,3 @@", " keep", "-gone one", "-gone two", " keep", " tail")
        self.assertEqual(((11, 12),), ranges)

    def test_added_lines_next_to_removed_lines_do_not_widen_the_range(self):
        ranges = self.ranges("@@ -10,3 +10,4 @@", " keep", "-old", "+new one", "+new two", " tail")
        self.assertEqual(((11, 11),), ranges)
        ranges = self.ranges("@@ -10,3 +10,4 @@", " keep", "+new one", "-old", " tail")
        self.assertEqual(((11, 11),), ranges)

    def test_added_lines_alone_are_a_one_line_range_at_the_old_line_they_follow(self):
        ranges = self.ranges("@@ -20,2 +20,4 @@", " first", " second", "+added", "+added too")
        self.assertEqual(((21, 21),), ranges)

    def test_added_lines_at_the_top_follow_line_one(self):
        self.assertEqual(((1, 1),), self.ranges("@@ -1,2 +1,3 @@", "+added", " first", " second"))
        self.assertEqual(((1, 1),), self.ranges("@@ -0,0 +1,2 @@", "+added", "+added too"))

    def test_context_lines_are_not_counted(self):
        ranges = self.ranges("@@ -1,7 +1,6 @@", " a", " b", "-c", " d", " e", " f", " g")
        self.assertEqual(((3, 3),), ranges)

    def test_every_hunk_and_every_block_gives_its_own_range(self):
        ranges = self.ranges("@@ -1,4 +1,3 @@", " a", "-b", " c", "-d",
                             "@@ -40,2 +39,3 @@", " x", " y", "+z")
        self.assertEqual(((2, 2), (4, 4), (41, 41)), ranges)

    def test_a_note_about_a_missing_final_line_feed_is_ignored(self):
        ranges = self.ranges("@@ -1,2 +1,2 @@", " a", "-b", "\\ No newline at end of file",
                             "+c", "\\ No newline at end of file")
        self.assertEqual(((2, 2),), ranges)

    def test_a_file_without_a_patch_is_a_whole_file_change(self):
        for entry in ({"filename": "a.bin", "status": "modified"},
                      {"filename": "a.bin", "status": "modified", "patch": ""},
                      {"filename": "b.py", "previous_filename": "a.py", "status": "renamed"}):
            changed = pr_blast_radius.changed_file(entry)
            self.assertEqual((), changed.ranges, entry)
            self.assertTrue(changed.whole_file, entry)

    def test_more_than_fifty_ranges_make_a_whole_file_change(self):
        def many(count):
            lines = [f"@@ -1,{2 * count} +1,{count} @@"]
            for _ in range(count):
                lines += [" keep", "-gone"]
            return hunk(*lines)

        fifty = pr_blast_radius.changed_file({"filename": "a.py", "patch": many(50)})
        self.assertEqual(50, len(fifty.ranges))
        self.assertFalse(fifty.whole_file)
        fifty_one = pr_blast_radius.changed_file({"filename": "a.py", "patch": many(51)})
        self.assertEqual((), fifty_one.ranges)
        self.assertTrue(fifty_one.whole_file)

    def test_a_renamed_files_ranges_belong_to_its_previous_path(self):
        changed = pr_blast_radius.changed_file({
            "filename": "new/name.py", "previous_filename": "old/name.py", "status": "renamed",
            "patch": hunk("@@ -3,2 +3,2 @@", " keep", "-old", "+new")})
        self.assertEqual(ChangedFile("new/name.py", "old/name.py", ((4, 4),), "renamed"), changed)
        self.assertEqual(("new/name.py", "old/name.py"), changed.paths)

    def test_a_file_that_was_not_renamed_has_one_path(self):
        changed = pr_blast_radius.changed_file({"filename": "a.py", "status": "modified",
                                                "patch": "@@ -1 +1 @@\n-a\n+b"})
        self.assertIsNone(changed.previous_path)
        self.assertEqual(("a.py",), changed.paths)
        self.assertEqual(((1, 1),), changed.ranges)

    def test_a_copied_file_has_no_previous_path_and_is_a_whole_file_change(self):
        changed = pr_blast_radius.changed_file({
            "filename": "new.py", "previous_filename": "src/old.py", "status": "copied",
            "patch": "@@ -1 +1 @@\n-a\n+b"})
        self.assertEqual("copied", changed.status)
        self.assertIsNone(changed.previous_path)
        self.assertEqual((), changed.ranges)
        self.assertEqual(("new.py",), changed.paths)

    def test_a_file_list_is_complete_only_when_every_changed_file_was_read(self):
        entries = [{"filename": f"f{n}.py"} for n in range(3)]
        self.assertTrue(pr_blast_radius.file_list(entries, 3).complete)
        self.assertFalse(pr_blast_radius.file_list(entries, 4).complete)
        self.assertFalse(pr_blast_radius.file_list(entries, 3000).complete)
        self.assertEqual(FileList([], False), pr_blast_radius.file_list([], 3000))
        self.assertEqual(3, len(pr_blast_radius.file_list(entries, 3).files))

    def test_the_file_list_limit_is_exactly_three_thousand_changed_files(self):
        def listed(count, changed_files):
            entries = [{"filename": f"f{n}.py"} for n in range(count)]
            return pr_blast_radius.file_list(entries, changed_files)

        self.assertTrue(listed(2999, 2999).complete)
        self.assertFalse(listed(2998, 2999).complete)
        self.assertFalse(listed(3000, 3000).complete)
        self.assertFalse(listed(3000, 3001).complete)

    def test_a_hunk_that_adds_after_old_line_n_follows_line_n(self):
        ranges = self.ranges("@@ -5,0 +6,2 @@", "+added", "+added too")
        self.assertEqual(((5, 5),), ranges)

    def test_a_hunk_header_without_counts_starts_at_its_old_line_not_its_new_one(self):
        ranges = self.ranges("@@ -7 +9 @@", "-gone", "+new")
        self.assertEqual(((7, 7),), ranges)

    def test_removed_lines_of_a_later_hunk_use_that_hunks_old_start(self):
        ranges = self.ranges(
            "@@ -2,2 +2,1 @@", " a", "-b",
            "@@ -30,4 +29,2 @@", " keep", "-gone one", "-gone two", " tail")
        self.assertEqual(((3, 3), (31, 32)), ranges)

    def test_a_removed_block_that_ends_at_the_next_hunk_header_is_kept(self):
        ranges = self.ranges(
            "@@ -10,3 +10,1 @@", " keep", "-gone one", "-gone two",
            "@@ -50,2 +48,1 @@", "-gone", " tail")
        self.assertEqual(((11, 12), (50, 50)), ranges)

    def test_a_non_string_file_name_is_refused(self):
        for entry in ({"filename": 7}, {"filename": "a.py", "previous_filename": 7},
                      {"filename": "a.py", "previous_filename": ["a.py"]}):
            with self.assertRaises(TypeError, msg=entry):
                pr_blast_radius.changed_file(entry)

    def test_a_file_renamed_away_from_a_level_setting_path_is_rated_high(self):
        for old in ("project-context.toml", "scripts/pr_blast_radius.py"):
            changed_entry = pr_blast_radius.changed_file({
                "filename": "docs/harmless.md", "previous_filename": old, "status": "renamed"})
            rating = pr_blast_radius.rate([changed_entry], True, CONFIG)
            self.assertEqual("high", rating.level, old)
            self.assertIn(f"`{old}`", rating.reason)


# -- rating (T004) ------------------------------------------------------------------------------


def changed(path, previous=None, status="modified"):
    return ChangedFile(path, previous, (), status)


CONFIG = BlastConfig(
    {"docs": "default", "code": "implementation", "ops": "critical-review", "notes": "default",
     "strict": "critical-review", "empty": "critical-review"},
    [Failure("data-loss", "rows are deleted for good", ["db/**"]),
     Failure("key-leak", "a signing key is exposed", ["keys/*"])],
    {"docs": ["docs/**", "**/*.md"], "code": ["src/**"], "ops": ["ops/**"],
     "notes": ["notes/**"], "strict": ["notes/secret/**"], "empty": []},
)


def rate(files, config=CONFIG, complete=True, **options):
    return pr_blast_radius.rate(files, complete, config, **options)


class RatingTest(unittest.TestCase):
    def test_an_incomplete_file_list_is_high(self):
        rating = rate([changed("docs/a.md")], complete=False)
        self.assertEqual("high", rating.level)
        self.assertEqual("critical-review", rating.profile)
        self.assertEqual("High: GitHub did not list every changed file, so the whole change counts.",
                         rating.reason)

    def test_a_low_api_budget_is_high(self):
        rating = rate([], complete=False, budget_low=True)
        self.assertEqual("high", rating.level)
        self.assertEqual("High: the API budget is low, so the files were not read.", rating.reason)

    def test_an_unreadable_configuration_is_high(self):
        rating = rate([changed("docs/a.md")], config=None, config_error=True)
        self.assertEqual(("high", "critical-review"), (rating.level, rating.profile))
        self.assertEqual("High: the risk configuration in project-context.toml could not be read.",
                         rating.reason)
        self.assertIsNone(rating.in_reach)

    def test_a_level_setting_file_is_high_and_named(self):
        rating = rate([changed("docs/a.md"), changed("project-context.toml"),
                       changed("scripts/pr_blast_radius.py")])
        self.assertEqual("high", rating.level)
        self.assertEqual("High: it changes files that set the level: `project-context.toml`, "
                         "`scripts/pr_blast_radius.py`.", rating.reason)

    def test_a_failure_in_reach_is_high_and_named(self):
        rating = rate([changed("docs/a.md"), changed("db/schema.sql")])
        self.assertEqual("high", rating.level)
        self.assertEqual("High: it changes `db/schema.sql`, in reach of data-loss.", rating.reason)
        self.assertEqual(["data-loss"], [failure.name for failure in rating.in_reach])

    def test_several_failures_are_joined_by_and_in_configuration_order(self):
        rating = rate([changed("keys/a.pem"), changed("db/schema.sql")])
        self.assertEqual("High: it changes `keys/a.pem`, `db/schema.sql`, in reach of data-loss "
                         "and key-leak.", rating.reason)
        self.assertEqual(["data-loss", "key-leak"], [failure.name for failure in rating.in_reach])

    def test_a_previous_path_counts_like_a_new_one(self):
        rating = rate([changed("docs/new.md", "db/old.sql", "renamed")])
        self.assertEqual("High: it changes `db/old.sql`, in reach of data-loss.", rating.reason)
        rating = rate([changed("docs/new.md", "project-context.toml", "renamed")])
        self.assertIn("`project-context.toml`", rating.reason)
        self.assertEqual("high", rating.level)
        rating = rate([changed("src/b.py", "docs/old.md", "renamed")])
        self.assertEqual("normal", rating.level)

    def test_the_rules_apply_in_order(self):
        everything = [changed("project-context.toml"), changed("db/schema.sql"), changed("src/a.py")]
        rating = rate(everything, complete=False, budget_low=True)
        self.assertIn("API budget", rating.reason)
        rating = rate(everything, complete=False)
        self.assertIn("did not list every changed file", rating.reason)
        rating = rate(everything, config_error=True)
        self.assertIn("could not be read", rating.reason)
        rating = rate(everything)
        self.assertIn("set the level", rating.reason)
        rating = rate(everything[1:])
        self.assertIn("in reach of", rating.reason)
        rating = rate(everything[2:])
        self.assertIn("route", rating.reason)

    def test_a_route_gives_its_profiles_level(self):
        cases = (("docs/a.md", "Low", "docs", "default"),
                 ("src/a.py", "Normal", "code", "implementation"),
                 ("ops/a.tf", "High", "ops", "critical-review"))
        for path, level, route, profile in cases:
            rating = rate([changed(path)])
            self.assertEqual((level.lower(), profile), (rating.level, rating.profile), path)
            self.assertEqual(f"{level}: `{path}` is in the {route} route.", rating.reason)

    def test_a_profile_other_than_the_three_known_ones_is_normal(self):
        config = BlastConfig({"web": "web-review"}, [], {"web": ["web/**"]})
        rating = rate([changed("web/a.js")], config=config)
        self.assertEqual(("normal", "web-review"), (rating.level, rating.profile))

    def test_a_path_in_no_route_is_normal_with_the_implementation_profile(self):
        rating = rate([changed("other/a.txt")])
        self.assertEqual(("normal", "implementation"), (rating.level, rating.profile))
        self.assertEqual("Normal: `other/a.txt` is in no route.", rating.reason)

    def test_a_route_without_paths_matches_no_file(self):
        rating = rate([changed("other/a.txt")])
        self.assertIn("no route", rating.reason)

    def test_the_highest_level_wins_and_the_first_file_at_that_level_decides(self):
        rating = rate([changed("docs/a.md"), changed("src/b.py"), changed("src/c.py")])
        self.assertEqual("Normal: `src/b.py` is in the code route.", rating.reason)
        rating = rate([changed("src/b.py"), changed("ops/a.tf"), changed("ops/b.tf")])
        self.assertEqual(("high", "critical-review"), (rating.level, rating.profile))
        self.assertEqual("High: `ops/a.tf` is in the ops route.", rating.reason)

    def test_the_route_giving_the_higher_level_wins_when_a_file_matches_two(self):
        rating = rate([changed("notes/secret/a.txt")])
        self.assertEqual("High: `notes/secret/a.txt` is in the strict route.", rating.reason)
        rating = rate([changed("ops/a.md")])  # docs (**/*.md) is low and earlier, ops is high
        self.assertEqual("High: `ops/a.md` is in the ops route.", rating.reason)

    def test_on_a_tie_between_routes_the_first_in_file_order_wins(self):
        rating = rate([changed("notes/a.md")])  # docs (**/*.md) and notes, both default
        self.assertEqual("Low: `notes/a.md` is in the docs route.", rating.reason)
        config = BlastConfig({"second": "default", "first": "default"}, [],
                             {"second": ["x/**"], "first": ["x/**"]})
        self.assertIn("second route", rate([changed("x/a")], config=config).reason)

    def test_a_renamed_file_takes_the_higher_level_of_its_new_or_previous_path(self):
        rating = rate([changed("docs/a.md", "ops/a.tf", "renamed")])
        self.assertEqual("High: `ops/a.tf` is in the ops route.", rating.reason)
        rating = rate([changed("ops/a.tf", "docs/a.md", "renamed")])
        self.assertEqual("High: `ops/a.tf` is in the ops route.", rating.reason)

    def test_a_renamed_file_in_equal_routes_takes_the_earlier_route_then_the_new_path(self):
        config = BlastConfig({"first": "web", "second": "web"}, [],
                             {"first": ["a/**"], "second": ["b/**"]})
        rating = rate([changed("b/x", "a/x", "renamed")], config=config)
        self.assertEqual("Normal: `a/x` is in the first route.", rating.reason)
        rating = rate([changed("a/x", "b/x", "renamed")], config=config)
        self.assertEqual("Normal: `a/x` is in the first route.", rating.reason)
        rating = rate([changed("a/new", "a/old", "renamed")], config=config)
        self.assertEqual("Normal: `a/new` is in the first route.", rating.reason)

    def test_no_files_is_low(self):
        rating = rate([])
        self.assertEqual(("low", "default"), (rating.level, rating.profile))
        self.assertEqual("Low: the pull request changes no files.", rating.reason)

    def test_without_a_route_table_every_file_is_normal(self):
        rating = rate([changed("docs/a.md")], config=BlastConfig({}, []))
        self.assertEqual(("normal", "implementation"), (rating.level, rating.profile))
        self.assertEqual("Normal: `docs/a.md` is in no route.", rating.reason)

    def test_the_profile_is_critical_review_whenever_the_level_is_high(self):
        for files, options in (([changed("db/a")], {}), ([changed("ops/a")], {}),
                               ([changed("project-context.toml")], {}),
                               ([], {"complete": False})):
            self.assertEqual("critical-review", rate(files, **options).profile)

    def test_in_reach_is_none_without_a_failure_list_and_empty_when_none_is_in_reach(self):
        self.assertIsNone(rate([changed("a")], config=BlastConfig({}, [])).in_reach)
        self.assertEqual([], rate([changed("docs/a.md")]).in_reach)

    def test_failures_are_listed_even_when_an_earlier_rule_decided(self):
        rating = rate([changed("project-context.toml"), changed("db/a.sql")])
        self.assertIn("set the level", rating.reason)
        self.assertEqual(["data-loss"], [failure.name for failure in rating.in_reach])

    def test_at_most_five_names_are_shown_then_the_rest_are_counted(self):
        files = [changed(f"db/f{n}.sql") for n in range(7)]
        rating = rate(files)
        self.assertEqual("High: it changes `db/f0.sql`, `db/f1.sql`, `db/f2.sql`, `db/f3.sql`, "
                         "`db/f4.sql` and 2 more, in reach of data-loss.", rating.reason)


# -- the level-setting files (T005) -------------------------------------------------------------

STDLIB_FREE_CONFIG = BlastConfig({"all": "default"}, [], {"all": ["**/*"]})


def level_of(*files):
    return pr_blast_radius.rate(list(files), True, STDLIB_FREE_CONFIG)


def imported_modules(path):
    """The names an `ast` walk finds imported in the file, nested imports included."""
    names = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            names.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            names.add(node.module.split(".")[0])
            if node.module == "scripts":
                names.update(alias.name for alias in node.names)
    return names


def script_closure():
    """`scripts/<name>.py` of the report script and of every script it imports, directly or not."""
    found, queue = set(), ["pr_blast_radius"]
    while queue:
        name = queue.pop()
        path = SCRIPTS / f"{name}.py"
        if name in found or not path.is_file():
            continue
        found.add(name)
        queue.extend(imported_modules(path))
    return sorted(found)


FILE_NAME_LITERAL = re.compile(r"\.?[A-Za-z0-9_][A-Za-z0-9_./-]*\.[A-Za-z0-9]+")


def file_name_literals(path):
    """Strings in the file that look like a file name with an extension other than `.py`."""
    found = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if (isinstance(node, ast.Constant) and isinstance(node.value, str)
                and FILE_NAME_LITERAL.fullmatch(node.value.lstrip("/"))
                and not node.value.endswith(".py")):
            found.add(node.value.lstrip("/"))
    return found


class LevelSettingFilesTest(unittest.TestCase):
    def test_every_change_under_workflows_or_actions_is_high(self):
        for path in (".github/workflows/ci.yml", ".github/workflows/sub/deep.yml",
                     ".github/workflows/pr-blast-radius.yml", ".github/actions/setup/action.yml",
                     ".github/actions/a/b/c.sh"):
            for status in ("added", "modified", "removed", "renamed"):
                rating = level_of(changed(path, status=status))
                self.assertEqual("high", rating.level, (path, status))
                self.assertIn(f"`{path}`", rating.reason)

    def test_a_workflow_renamed_away_or_a_file_renamed_into_one_is_high(self):
        self.assertEqual("high", level_of(changed("docs/a.yml", ".github/workflows/a.yml",
                                                  "renamed")).level)
        self.assertEqual("high", level_of(changed(".github/workflows/a.yml", "docs/a.yml",
                                                  "renamed")).level)

    def test_other_files_under_dot_github_are_not_level_setting_by_themselves(self):
        self.assertEqual("low", level_of(changed(".github/pull_request_template.md")).level)

    def test_an_added_script_named_like_a_standard_module_is_high(self):
        for name in ("json", "re", "subprocess", "tomllib", "argparse"):
            self.assertIn(name, sys.stdlib_module_names)
            for status in ("added", "renamed"):
                path = f"scripts/{name}.py"
                self.assertEqual("high", level_of(changed(path, status=status)).level,
                                 (path, status))
        rating = level_of(changed("scripts/json.py", "scripts/old.py", "renamed"))
        self.assertIn("`scripts/json.py`", rating.reason)

    def test_a_package_bytecode_or_extension_that_shadows_a_module_is_high(self):
        for path in ("scripts/json/__init__.py", "scripts/json.pyc", "scripts/json.so",
                     "scripts/blast_radius.abi3.so", "scripts/blast_radius/x.py",
                     "scripts/path_globs.cpython-312-darwin.so", "scripts/re/sub/deep.py",
                     "scripts/json.pyd", "scripts/blast_radius.pyc", "scripts/json.txt",
                     "scripts/json", "scripts/blast_radius", "scripts/re.d"):
            for status in ("added", "modified", "renamed"):
                rating = level_of(changed(path, status=status))
                self.assertEqual("high", rating.level, (path, status))
                self.assertIn(f"`{path}`", rating.reason)

    def test_anything_under_pycache_is_high(self):
        for path in ("scripts/__pycache__/json.cpython-312.pyc", "scripts/__pycache__/x.txt"):
            self.assertEqual("high", level_of(changed(path, status="added")).level, path)

    def test_a_previous_path_that_shadowed_a_module_is_high(self):
        rating = level_of(changed("docs/a.md", "scripts/json/__init__.py", "renamed"))
        self.assertEqual("high", rating.level)
        self.assertIn("`scripts/json/__init__.py`", rating.reason)

    def test_names_that_shadow_nothing_are_not_level_setting(self):
        for path in ("scripts/fixtures/x.txt", "scripts/fixtures/__init__.py",
                     "scripts/not_a_module_name.so", "scripts/not_a_module_name/x.py",
                     "scripts/data.json", "docs/json/__init__.py",
                     "scripts/sub/json/x.py"):
            self.assertEqual("low", level_of(changed(path, status="added")).level, path)

    def test_other_scripts_and_other_places_are_not_shadowing(self):
        self.assertEqual("low", level_of(changed("scripts/not_a_module_name.py", status="added")).level)
        self.assertEqual("low", level_of(changed("scripts/json.py", status="modified")).level)
        self.assertEqual("low", level_of(changed("scripts/sub/json.py", status="added")).level)
        self.assertEqual("low", level_of(changed("other/json.py", status="added")).level)

    def test_a_copied_file_counts_at_its_new_path_and_not_its_source(self):
        copy = pr_blast_radius.changed_file({
            "filename": "docs/a.md", "previous_filename": "scripts/json/__init__.py",
            "status": "copied", "patch": "@@ -1 +1 @@\n-a\n+b"})
        self.assertEqual("low", level_of(copy).level)
        copy = pr_blast_radius.changed_file({
            "filename": "scripts/json.py", "previous_filename": "docs/a.md", "status": "copied"})
        rating = level_of(copy)
        self.assertEqual("high", rating.level)
        self.assertIn("`scripts/json.py`", rating.reason)
        copy = pr_blast_radius.changed_file({
            "filename": ".github/workflows/ci.yml", "previous_filename": "docs/a.md",
            "status": "copied", "patch": "@@ -1 +1 @@\n-a\n+b"})
        self.assertEqual("high", level_of(copy).level)

    def test_the_listed_files_exist(self):
        # project-context.toml is not in the published template; a project creates it.
        for path in set(pr_blast_radius.LEVEL_FILES) - {"project-context.toml"}:
            self.assertTrue((ROOT / path).is_file(), path)

    def test_every_script_the_report_imports_is_listed(self):
        closure = script_closure()
        self.assertIn("blast_radius", closure)
        self.assertIn("check_roadmap_dependencies", closure)  # imported two steps away
        missing = [name for name in closure
                   if f"scripts/{name}.py" not in pr_blast_radius.LEVEL_FILES]
        self.assertEqual([], missing)

    def test_every_listed_script_changes_the_level(self):
        for path in pr_blast_radius.LEVEL_FILES:
            self.assertEqual("high", level_of(changed(path)).level, path)

    def test_every_file_name_the_scripts_mention_is_listed_or_known_not_to_set_the_level(self):
        known = set(pr_blast_radius.LEVEL_FILES) | set(pr_blast_radius.NON_LEVEL_FILES)
        unlisted = {}
        for name in script_closure():
            for literal in file_name_literals(SCRIPTS / f"{name}.py"):
                if literal not in known:
                    unlisted.setdefault(literal, []).append(f"{name}.py")
        self.assertEqual({}, unlisted)

    def test_a_file_name_that_is_listed_as_not_setting_the_level_is_not_also_a_level_file(self):
        both = set(pr_blast_radius.LEVEL_FILES) & set(pr_blast_radius.NON_LEVEL_FILES)
        self.assertEqual(set(), both)

    def test_the_literal_scan_finds_the_names_it_is_meant_to_find(self):
        found = file_name_literals(SCRIPTS / "project_context.py")
        self.assertIn("agent-definitions/agents.toml", found)
        self.assertIn("project-context.toml", found)


# -- rendering (T006) ---------------------------------------------------------------------------

HEAD = "a" * 40
RULES = "b" * 40
MARKER = re.compile(
    r"<!-- pr-blast-radius: level=(low|normal|high|none) profile=([a-z0-9-]+|none) "
    r"rules=[0-9a-f]{40} head=[0-9a-f]{40} -->")


def rating_of(*paths, **options):
    return pr_blast_radius.rate([changed(path) for path in paths], True, CONFIG, **options)


class RenderingTest(unittest.TestCase):
    def test_the_rated_comment_has_these_lines_in_this_order(self):
        rating = rating_of("db/schema.sql")
        text = pr_blast_radius.render_report(rating, HEAD, RULES)
        self.assertEqual("\n".join([
            "## Blast radius: high",
            "",
            "High: it changes `db/schema.sql`, in reach of data-loss.",
            "",
            "- Irreversible failures:",
            "  - data-loss \u2014 rows are deleted for good",
            "- Review profile: critical-review",
            "",
            "Rated aaaaaaa with the rules at bbbbbbb. The level is worked out by CI from the diff; "
            "it never blocks the merge.",
            "",
            f"<!-- pr-blast-radius: level=high profile=critical-review rules={RULES} head={HEAD} -->",
        ]), text)

    def test_every_failure_in_reach_has_its_own_line(self):
        text = pr_blast_radius.render_report(rating_of("db/a", "keys/b"), HEAD, RULES)
        self.assertIn("- Irreversible failures:\n  - data-loss \u2014 rows are deleted for good\n"
                      "  - key-leak \u2014 a signing key is exposed\n- Review profile:", text)

    def test_none_in_reach_and_none_configured_read_differently(self):
        text = pr_blast_radius.render_report(rating_of("docs/a.md"), HEAD, RULES)
        self.assertIn("- Irreversible failures: none in reach\n", text)
        self.assertIn("## Blast radius: low\n\nLow: `docs/a.md` is in the docs route.", text)
        unconfigured = pr_blast_radius.rate([changed("a.txt")], True, BlastConfig({}, []))
        text = pr_blast_radius.render_report(unconfigured, HEAD, RULES)
        self.assertIn("- Irreversible failures: none configured\n", text)
        self.assertIn("- Review profile: implementation\n", text)

    def test_a_configuration_that_could_not_be_read_says_not_checked(self):
        rating = pr_blast_radius.rate([], True, None, config_error=True)
        text = pr_blast_radius.render_report(rating, HEAD, RULES)
        self.assertIn("- Irreversible failures: not checked\n", text)
        self.assertNotIn("none configured", text)

    def test_an_incomplete_file_list_or_a_low_budget_says_not_checked_even_with_a_partial_reach(self):
        for options in ({"complete": False}, {"budget_low": True}):
            rating = rate([changed("db/schema.sql")], **options)
            text = pr_blast_radius.render_report(rating, HEAD, RULES)
            self.assertIn("- Irreversible failures: not checked\n- Review profile:", text, options)
            self.assertNotIn("data-loss", text.split("Rated ")[0].split("- Irreversible")[1])
        rating = rate([], complete=False, budget_low=True)
        self.assertIn("- Irreversible failures: not checked\n",
                      pr_blast_radius.render_report(rating, HEAD, RULES))

    def test_a_checked_rating_still_lists_or_says_none(self):
        rating = rate([changed("db/schema.sql"), changed("project-context.toml")])
        self.assertIn("  - data-loss —", pr_blast_radius.render_report(rating, HEAD, RULES))

    def test_at_most_five_names_then_the_count_reach_the_comment(self):
        text = pr_blast_radius.render_report(
            rating_of(*[f"db/f{n}.sql" for n in range(9)]), HEAD, RULES)
        self.assertIn("`db/f4.sql` and 4 more, in reach of data-loss.", text)
        self.assertNotIn("db/f5.sql", text)

    def test_the_phase_one_comment_has_no_overlaps_or_compared_line(self):
        text = pr_blast_radius.render_report(rating_of("docs/a.md"), HEAD, RULES)
        self.assertNotIn("Overlaps", text)
        self.assertNotIn("Compared", text)

    def test_the_marker_line_is_the_last_line_and_fullmatches_the_contract(self):
        for rating in (rating_of("docs/a.md"), rating_of("src/a.py"), rating_of("db/a"),
                       rating_of(), pr_blast_radius.rate([], True, None, config_error=True)):
            last = pr_blast_radius.render_report(rating, HEAD, RULES).split("\n")[-1]
            found = MARKER.fullmatch(last)
            self.assertTrue(found, last)
            self.assertEqual((rating.level, rating.profile), found.groups())
        self.assertTrue(pr_blast_radius.REPORT_MARKER.fullmatch(last))

    def test_a_profile_the_marker_cannot_hold_is_written_as_none(self):
        config = BlastConfig({"web": "Web_Review"}, [], {"web": ["web/**"]})
        rating = pr_blast_radius.rate([changed("web/a.js")], True, config)
        text = pr_blast_radius.render_report(rating, HEAD, RULES)
        self.assertIn("- Review profile: Web_Review\n", text)
        self.assertRegex(text.split("\n")[-1], r" profile=none ")

    def test_the_door_note_follows_the_review_profile_line(self):
        text = pr_blast_radius.render_report(rating_of("db/a"), HEAD, RULES, door_note=True)
        self.assertIn("- Review profile: critical-review\n\n"
                      "The pull request says two-way; this change is rated high.\n\nRated ", text)
        text = pr_blast_radius.render_report(rating_of("db/a"), HEAD, RULES)
        self.assertNotIn("two-way", text)

    def test_the_rated_footer_links_the_run_when_there_is_a_run_url(self):
        url = "https://github.com/o/r/actions/runs/42"
        text = pr_blast_radius.render_report(rating_of("docs/a.md"), HEAD, RULES, run_url=url)
        self.assertIn(f"Rated aaaaaaa with the rules at {RULES[:7]} in [this run]({url}). "
                      "The level is worked out by CI from the diff; it never blocks the merge.",
                      text)
        self.assertTrue(MARKER.fullmatch(text.split("\n")[-1]))
        plain = pr_blast_radius.render_report(rating_of("docs/a.md"), HEAD, RULES)
        self.assertIn(f"with the rules at {RULES[:7]}. The level is worked out", plain)
        self.assertNotIn("this run", plain)

    def test_the_not_rated_form_links_the_run_when_there_is_a_run_url(self):
        url = "https://github.com/o/r/actions/runs/42"
        text = pr_blast_radius.render_not_rated(HEAD, RULES, run_url=url)
        self.assertIn(f"could not rate aaaaaaa; see [the workflow run]({url}). The next push",
                      text)
        self.assertTrue(MARKER.fullmatch(text.split("\n")[-1]))

    def test_the_run_url_needs_all_three_variables_well_formed(self):
        good = {"GITHUB_SERVER_URL": "https://github.com", "GITHUB_REPOSITORY": "o/r.x_y-z",
                "GITHUB_RUN_ID": "123"}
        self.assertEqual("https://github.com/o/r.x_y-z/actions/runs/123",
                         pr_blast_radius.run_url(good))
        self.assertEqual("https://ghe.example.com/o/r/actions/runs/1",
                         pr_blast_radius.run_url({**good, "GITHUB_SERVER_URL":
                                                  "https://ghe.example.com",
                                                  "GITHUB_REPOSITORY": "o/r",
                                                  "GITHUB_RUN_ID": "1"}))
        self.assertIsNone(pr_blast_radius.run_url({}))
        bad = {"GITHUB_SERVER_URL": ["http://github.com", "https://github.com/x",
                                     "https://github.com:8080", "https://", "https://a b",
                                     "https://github.com/", ""],
               "GITHUB_REPOSITORY": ["o", "o/r/s", "o/r )", "/r", "", "../..", "./x", "o/.r"],
               "GITHUB_RUN_ID": ["abc", "12 3", "-1", "1\n", ""]}
        for name, values in bad.items():
            for value in values:
                self.assertIsNone(pr_blast_radius.run_url({**good, name: value}), (name, value))
            missing = {key: val for key, val in good.items() if key != name}
            self.assertIsNone(pr_blast_radius.run_url(missing), name)

    def test_the_compared_line_says_one_not_1_plural(self):
        one = pr_blast_radius.PrCounts(1, 1, 1, 1, 1, 0, False)
        self.assertEqual(
            "- Compared: 1 pull request, 1 issue and 1 feature in progress (1 names no files; "
            "1 pull request not compared; skipped 0 from outside contributors)",
            pr_blast_radius.compared_text(one))
        zero = pr_blast_radius.PrCounts(0, 0, 0, 0, 0, 0, False)
        self.assertEqual(
            "- Compared: 0 pull requests, 0 issues and 0 features in progress (0 name no files; "
            "0 pull requests not compared; skipped 0 from outside contributors)",
            pr_blast_radius.compared_text(zero))
        two = pr_blast_radius.PrCounts(2, 2, 2, 2, 2, 3, True)
        self.assertEqual(
            "- Compared: 2 pull requests, 2 issues and 2 features in progress (2 name no files; "
            "2 pull requests not compared; older open pull requests may not be compared; "
            "skipped 3 from outside contributors)", pr_blast_radius.compared_text(two))

    def test_the_not_rated_form_replaces_the_whole_body(self):
        text = pr_blast_radius.render_not_rated(HEAD, RULES)
        self.assertEqual("\n".join([
            "## Blast radius: not rated",
            "",
            "The latest run could not rate aaaaaaa; see the workflow run. The next push rates it again.",
            "",
            f"<!-- pr-blast-radius: level=none profile=none rules={RULES} head={HEAD} -->",
        ]), text)
        self.assertTrue(MARKER.fullmatch(text.split("\n")[-1]))


class DoorNoteTest(unittest.TestCase):
    def mismatch(self, body, level="high"):
        return pr_blast_radius.door_mismatch(body, level)

    def test_a_two_way_door_and_a_high_level_is_a_mismatch(self):
        self.assertTrue(self.mismatch("## Merge danger\n\nDoor: two-way\n"))
        self.assertTrue(self.mismatch("- **Door:** two-way \u2014 easy to revert"))

    def test_no_mismatch_for_another_level_or_door(self):
        self.assertFalse(self.mismatch("Door: two-way", level="normal"))
        self.assertFalse(self.mismatch("Door: two-way", level="low"))
        self.assertFalse(self.mismatch("Door: one-way"))
        self.assertFalse(self.mismatch("nothing about a door"))
        self.assertFalse(self.mismatch(""))
        self.assertFalse(self.mismatch(None))

    def test_a_door_line_in_a_comment_or_code_block_does_not_count(self):
        self.assertFalse(self.mismatch("<!-- Door: two-way -->\ntext"))
        self.assertFalse(self.mismatch("```\nDoor: two-way\n```"))
        self.assertFalse(self.mismatch("~~~\nDoor: two-way\n~~~\n"))

    def test_the_first_visible_door_line_decides_like_the_door_check(self):
        self.assertFalse(self.mismatch("Door: one-way\nDoor: two-way"))
        self.assertTrue(self.mismatch("<!-- Door: one-way -->\nDoor: two-way"))


# -- file names the author chose (T007) ---------------------------------------------------------

UNSAFE_NAMES = ("src/a`b.py", "src/<!--x.py", "src/@team.py", "src/#123.py", "src/[x](y).py",
                "src/a b.py", "src/\u00e9.py", "src/a\nb.py", "src/a.py\n", "src/*.py", "src/a|b.py")
NO_NAME = "a file whose name cannot be shown"


class SafeNameTest(unittest.TestCase):
    def test_a_name_of_letters_digits_and_allowed_marks_is_shown_in_backticks(self):
        for name in ("src/a.py", "A-b_c.d+e/f", ".github/workflows/x.yml", "a" * 300):
            self.assertEqual(f"`{name}`", pr_blast_radius.shown_path(name))

    def test_any_other_name_is_not_shown(self):
        for name in UNSAFE_NAMES:
            self.assertEqual(NO_NAME, pr_blast_radius.shown_path(name), repr(name))

    def test_an_unsafe_name_in_a_failure_reason_is_not_shown_and_still_counts(self):
        for name in UNSAFE_NAMES:
            if not name.startswith("src/"):
                continue
            path = "db/" + name.removeprefix("src/")
            rating = rating_of(path)
            self.assertEqual(f"High: it changes {NO_NAME}, in reach of data-loss.", rating.reason)
            self.assertEqual("high", rating.level)

    def test_an_unsafe_name_in_a_route_reason_is_not_shown_and_still_counts(self):
        rating = rating_of("src/@team.py")
        self.assertEqual(f"Normal: {NO_NAME} is in the code route.", rating.reason)

    def test_an_unsafe_level_setting_name_is_not_shown_and_still_counts(self):
        rating = rating_of(".github/workflows/a b.yml", "project-context.toml")
        self.assertEqual(f"High: it changes files that set the level: {NO_NAME}, "
                         "`project-context.toml`.", rating.reason)

    def test_an_unsafe_previous_name_is_not_shown_and_still_counts(self):
        rating = pr_blast_radius.rate([changed("docs/a.md", "db/@x.sql", "renamed")], True, CONFIG)
        self.assertEqual(f"High: it changes {NO_NAME}, in reach of data-loss.", rating.reason)

    def test_unsafe_names_never_reach_the_comment(self):
        for name in UNSAFE_NAMES:
            if name.startswith("src/"):
                path = "db/" + name.removeprefix("src/")
                text = pr_blast_radius.render_report(rating_of(path), HEAD, RULES)
                self.assertNotIn(path, text)
                self.assertNotIn(path.split("/", 1)[1], text)

    def test_the_names_beyond_five_are_counted_whether_or_not_they_can_be_shown(self):
        paths = [f"db/{n}.sql" for n in range(3)] + [f"db/a b{n}.sql" for n in range(4)]
        rating = rating_of(*paths)
        self.assertEqual(f"High: it changes `db/0.sql`, `db/1.sql`, `db/2.sql`, {NO_NAME}, "
                         f"{NO_NAME} and 2 more, in reach of data-loss.", rating.reason)


# -- running the command (T008, T009) -----------------------------------------------------------

CONTEXT = """[project]
name = "example"
description = "An example."

[github_project]
owner = "example-org"
number = 1

[review]
required_approvals = 0

[blast_radius.routes]
docs = { profile = "default", paths = ["docs/**"] }
code = { profile = "implementation", paths = ["src/**"] }

[[blast_radius.irreversible_failures]]
name = "data-loss"
outcome = "rows are deleted for good"
paths = ["db/**"]
"""
GIT_ENV = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}


def make_rules_repo(root, context=CONTEXT):
    """A Git repository with a commit holding the configuration; returns its HEAD id."""
    (root / "agent-definitions").mkdir()
    (root / "agent-definitions" / "agents.toml").write_text(
        (ROOT / "agent-definitions" / "agents.toml").read_text(encoding="utf-8"), encoding="utf-8")
    (root / "project-context.toml").write_text(context, encoding="utf-8")
    for command in (["init", "-q", "-b", "main"], ["add", "-A"],
                    ["-c", "user.name=t", "-c", "user.email=t@example.com",
                     "-c", "commit.gpgsign=false", "commit", "-q", "-m", "rules"]):
        subprocess.run(["git", "-C", str(root), *command], check=True, capture_output=True,
                       env=GIT_ENV)
    done = subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"], check=True,
                          capture_output=True, text=True, env=GIT_ENV)
    return done.stdout.strip()


def entry(path, status="modified", patch="@@ -1 +1 @@\n-a\n+b", **more):
    return {"filename": path, "status": status, "patch": patch, **more}


class RunTestCase(unittest.TestCase):
    PR = 7

    def setUp(self):
        self.fake = FakeGitHub(login="github-actions[bot]")
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.rules = make_rules_repo(self.root)
        for patcher in (patch.object(blast_radius, "gh", self.fake),
                        patch.dict(os.environ, {"GITHUB_REPOSITORY": "o/r",
                                                "GITHUB_ACTIONS": "true"})):
            patcher.start()
            self.addCleanup(patcher.stop)
        for name in ("GITHUB_SERVER_URL", "GITHUB_RUN_ID"):  # a real run sets them
            os.environ.pop(name, None)

    def add_pr(self, files=(), **options):
        self.fake.add_pull_request(self.PR, "Title", files=list(files), **options)
        return self.fake.pull_requests[self.PR]["head"]["sha"]

    def run_main(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = pr_blast_radius.main([*argv], root=self.root)
        return code, out.getvalue(), err.getvalue()

    def endpoints(self):
        """The API endpoints called, in order, without the repository or the query string."""
        found = []
        for call in self.fake.calls:
            if call[0] == "api":
                path = next(arg for arg in call[1:] if arg.startswith(("repos/", "rate_limit")))
                found.append(path.split("?")[0].removeprefix("repos/o/r/"))
        return found

    def writes(self):
        return [call for call in self.fake.calls if is_mutating(call)]

    def bodies(self):
        return [comment["body"] if isinstance(comment, dict) else comment
                for comment in self.fake.comments.get(self.PR, []) if comment is not None]


class ArgumentsTest(RunTestCase):
    def test_a_pull_request_number_must_be_a_positive_integer(self):
        for value in ("abc", "0", "-3", "+5", "1.5", "", " 7", "7 ", "\u0663", "0x10", "1" * 12):
            code, out, err = self.run_main(value)
            self.assertEqual(1, code, repr(value))
            self.assertTrue(err.startswith("Error:"), err)
        self.assertEqual([], self.fake.calls)

    def test_apply_and_not_rated_cannot_be_combined(self):
        self.assertEqual(1, self.run_main("7", "--apply", "--not-rated")[0])
        self.assertEqual([], self.fake.calls)

    def test_the_repository_is_taken_from_the_environment_else_from_gh(self):
        self.add_pr()
        self.run_main("7")
        self.assertNotIn(("repo", "view", "--json", "nameWithOwner", "--jq", ".nameWithOwner"),
                         self.fake.calls)
        del os.environ["GITHUB_REPOSITORY"]
        self.fake.calls.clear()
        self.assertEqual(0, self.run_main("7")[0])
        self.assertEqual(("repo", "view", "--json", "nameWithOwner", "--jq", ".nameWithOwner"),
                         self.fake.calls[0])
        os.environ["GITHUB_REPOSITORY"] = "not a repository"
        self.assertEqual(1, self.run_main("7")[0])


class ReadOrderTest(RunTestCase):
    def test_the_reads_happen_in_this_order(self):
        self.add_pr([entry("docs/a.md")])
        code, out, err = self.run_main("7")
        self.assertEqual(0, code, err)
        self.assertEqual(["rate_limit", "pulls/7", "pulls/7/files",
                          "rate_limit", "pulls", "issues", "pulls/7"], self.endpoints())

    def test_a_run_without_apply_prints_the_comment_and_writes_nothing(self):
        head = self.add_pr([entry("docs/a.md")])
        del os.environ["GITHUB_ACTIONS"]
        code, out, err = self.run_main("7")
        self.assertEqual(0, code, err)
        self.assertEqual([], self.fake.mutations())
        self.assertTrue(out.startswith("## Blast radius: low\n"), out)
        self.assertIn(f"head={head} -->", out.rstrip("\n").split("\n")[-1])
        self.assertIn(f"rules={self.rules} ", out)

    def test_a_pull_request_that_moved_while_it_was_rated_writes_nothing(self):
        self.add_pr([entry("docs/a.md")])
        reads = []

        def move(args):
            if "repos/o/r/pulls/7" in args:
                reads.append(args)
                if len(reads) == 2:
                    self.fake.pull_requests[7]["head"]["sha"] = "f" * 40

        self.fake.before_call = move
        code, out, err = self.run_main("7", "--apply")
        self.assertEqual(0, code, err)
        self.assertEqual([], self.fake.mutations())
        self.assertEqual([], self.bodies())
        self.assertIn("changed while it was rated", out + err)

    def test_the_comment_names_the_head_read_first(self):
        head = self.add_pr([entry("docs/a.md")])
        self.run_main("7", "--apply")
        self.assertIn(f"head={head} -->", self.bodies()[0])

    def test_the_diff_is_rated_with_the_rules_of_the_checkout(self):
        self.add_pr([entry("db/schema.sql")])
        self.run_main("7", "--apply")
        self.assertIn("## Blast radius: high", self.bodies()[0])
        self.assertIn("in reach of data-loss", self.bodies()[0])

    def test_a_pull_request_that_changes_no_files_is_low(self):
        self.add_pr([])
        self.run_main("7", "--apply")
        self.assertEqual(["rate_limit", "pulls/7", "pulls/7"], self.endpoints()[:3])
        self.assertIn("## Blast radius: low\n\nLow: the pull request changes no files.",
                      self.bodies()[0])

    def test_a_configuration_that_cannot_be_read_makes_the_level_high(self):
        (self.root / "project-context.toml").write_text("this is [not toml", encoding="utf-8")
        self.add_pr([entry("docs/a.md")])
        self.run_main("7", "--apply")
        self.assertIn("High: the risk configuration in project-context.toml could not be read.",
                      self.bodies()[0])

    def test_a_missing_configuration_means_nothing_is_configured(self):
        (self.root / "project-context.toml").unlink()
        self.add_pr([entry("docs/a.md")])
        self.run_main("7", "--apply")
        self.assertIn("## Blast radius: normal", self.bodies()[0])
        self.assertIn("- Irreversible failures: none configured", self.bodies()[0])

    def test_the_door_note_is_added_for_a_two_way_door_and_a_high_level(self):
        self.add_pr([entry("db/schema.sql")], body="## Merge danger\n\nDoor: two-way\n")
        self.run_main("7", "--apply")
        self.assertIn(pr_blast_radius.DOOR_NOTE, self.bodies()[0])

    def test_any_unexpected_error_exits_two_with_a_fixed_phrase_and_no_traceback(self):
        self.add_pr([entry("docs/a.md")])
        for error in (KeyboardInterrupt(), MemoryError(), RuntimeError("boom")):
            with patch.object(pr_blast_radius, "read_remaining", side_effect=error):
                code, out, err = self.run_main("7")
            self.assertEqual(2, code, repr(error))
            self.assertTrue(err.startswith("Error: something went wrong"), err)
            self.assertNotIn("Traceback", err)

    def test_an_error_without_a_message_shows_its_type_name(self):
        self.add_pr([entry("docs/a.md")])
        with patch.object(pr_blast_radius, "read_remaining", side_effect=KeyboardInterrupt()):
            code, out, err = self.run_main("7")
        self.assertEqual(2, code)
        self.assertEqual("Error: something went wrong: KeyboardInterrupt\n", err)
        with patch.object(pr_blast_radius, "read_remaining", side_effect=RuntimeError("boom")):
            self.assertEqual("Error: something went wrong: boom\n", self.run_main("7")[2])

    def test_the_run_link_is_built_from_the_environment_and_written(self):
        self.add_pr([entry("docs/a.md")])
        env = {"GITHUB_SERVER_URL": "https://github.com", "GITHUB_RUN_ID": "99"}
        with patch.dict(os.environ, env):
            self.assertEqual(0, self.run_main("7", "--apply")[0])
        self.assertIn("in [this run](https://github.com/o/r/actions/runs/99). The level",
                      self.bodies()[0])
        self.assertEqual(0, self.run_main("7", "--apply")[0])
        self.assertNotIn("this run", self.bodies()[0])

    def test_a_printed_report_has_no_run_link(self):
        self.add_pr([entry("docs/a.md")])
        env = {"GITHUB_SERVER_URL": "https://github.com", "GITHUB_RUN_ID": "99"}
        with patch.dict(os.environ, env):
            code, out, _ = self.run_main("7")
        self.assertEqual(0, code)
        self.assertIn("Rated ", out)
        self.assertNotIn("this run", out)

    def test_a_malformed_run_environment_gives_no_link(self):
        self.add_pr([entry("docs/a.md")])
        env = {"GITHUB_SERVER_URL": "http://github.com", "GITHUB_RUN_ID": "99"}
        with patch.dict(os.environ, env):
            self.assertEqual(0, self.run_main("7", "--apply")[0])
        self.assertNotIn("this run", self.bodies()[0])

    def test_a_not_rated_comment_links_the_run(self):
        self.add_pr([entry("docs/a.md")])
        self.run_main("7", "--apply")
        self.fake.pull_requests[self.PR]["head"]["sha"] = "2" * 40
        env = {"GITHUB_SERVER_URL": "https://github.com", "GITHUB_RUN_ID": "99"}
        with patch.dict(os.environ, env):
            self.assertEqual(0, self.run_main("7", "--not-rated")[0])
        self.assertIn("see [the workflow run](https://github.com/o/r/actions/runs/99).",
                      self.bodies()[0])

    def test_a_system_exit_is_not_turned_into_an_error(self):
        self.add_pr([entry("docs/a.md")])
        with patch.object(pr_blast_radius, "read_remaining", side_effect=SystemExit(5)):
            with self.assertRaises(SystemExit) as raised:
                self.run_main("7")
        self.assertEqual(5, raised.exception.code)

    def test_a_pull_request_that_cannot_be_read_exits_two_and_writes_nothing(self):
        self.add_pr([entry("docs/a.md")])
        self.fake.fail_on = lambda args: "repos/o/r/pulls/7" in args
        code, out, err = self.run_main("7", "--apply")
        self.assertEqual(2, code)
        self.assertTrue(err.startswith("Error:"), err)
        self.assertEqual([], self.fake.mutations())

    def test_a_missing_pull_request_exits_two(self):
        self.assertEqual(2, self.run_main("7")[0])


class IsolatedRunTest(unittest.TestCase):
    def test_the_script_runs_under_isolated_mode_from_another_directory(self):
        with tempfile.TemporaryDirectory() as elsewhere:
            done = subprocess.run(
                [sys.executable, "-I", "--check-hash-based-pycs", "always",
                 str(SCRIPTS / "pr_blast_radius.py"), "--help"],
                cwd=elsewhere, capture_output=True, text=True, check=False)
        self.assertEqual(0, done.returncode, done.stderr)
        self.assertIn("PR_NUMBER", done.stdout)


class BoundsTest(RunTestCase):
    def test_three_thousand_changed_files_read_no_file_page_and_are_high(self):
        self.add_pr([entry("docs/a.md")], changed_files=3000)
        self.run_main("7", "--apply")
        self.assertNotIn("pulls/7/files", self.endpoints())
        self.assertIn("High: GitHub did not list every changed file, so the whole change counts.",
                      self.bodies()[0])

    def test_fewer_entries_than_changed_files_are_high(self):
        self.add_pr([entry("docs/a.md")], changed_files=2)
        self.run_main("7", "--apply")
        self.assertIn("High: GitHub did not list every changed file", self.bodies()[0])

    def test_every_file_page_is_read_and_all_files_count(self):
        files = [entry(f"docs/f{n}.md") for n in range(250)] + [entry("db/last.sql")]
        self.add_pr(files)
        self.run_main("7", "--apply")
        pages = [call for call in self.fake.calls if "pulls/7/files" in " ".join(call)]
        self.assertEqual(3, len(pages))
        self.assertTrue(all("per_page=100" in " ".join(call) for call in pages))
        self.assertIn("in reach of data-loss", self.bodies()[0])

    def test_below_one_hundred_remaining_requests_no_file_page_is_read(self):
        self.add_pr([entry("docs/a.md")])
        self.fake.rate_limit["core"] = 99
        self.run_main("7", "--apply")
        self.assertNotIn("pulls/7/files", self.endpoints())
        self.assertIn("High: the API budget is low, so the files were not read.", self.bodies()[0])

    def test_exactly_one_hundred_remaining_requests_still_read_the_files(self):
        self.add_pr([entry("docs/a.md")])
        self.fake.rate_limit["core"] = 100
        self.run_main("7", "--apply")
        self.assertIn("pulls/7/files", self.endpoints())
        self.assertIn("## Blast radius: low", self.bodies()[0])

    def test_the_quota_is_read_again_before_every_page_after_the_first(self):
        self.add_pr([entry(f"docs/f{n}.md") for n in range(250)])
        self.run_main("7", "--apply")
        files = [i for i, name in enumerate(self.endpoints()) if name == "pulls/7/files"]
        limits = [i for i, name in enumerate(self.endpoints()) if name == "rate_limit"]
        self.assertEqual(3, len(files))
        # once at the start, then before pages two and three, then before the overlaps
        self.assertEqual(4, len(limits))
        self.assertTrue(files[0] < limits[1] < files[1] < limits[2] < files[2] < limits[3])

    def test_a_quota_that_runs_low_between_pages_stops_the_reading(self):
        self.add_pr([entry(f"docs/f{n}.md") for n in range(250)])
        reads = []

        def drain(args):
            if "rate_limit" in args:
                reads.append(args)
                if len(reads) == 2:
                    self.fake.rate_limit["core"] = 50

        self.fake.before_call = drain
        self.run_main("7", "--apply")
        self.assertEqual(1, self.endpoints().count("pulls/7/files"))
        self.assertIn("High: the API budget is low, so the files were not read.", self.bodies()[0])


class CommentWritingTest(RunTestCase):
    def report(self, head="1" * 40, level="normal"):
        rating = pr_blast_radius.Rating(level, "implementation", f"{level.capitalize()}: x.", [])
        return pr_blast_radius.render_report(rating, head, self.rules)

    def comment(self, body, login="github-actions[bot]"):
        self.fake.add_comment(self.PR, body, login=login)
        return len(self.fake.comments[self.PR])

    def patches(self):
        return [call for call in self.fake.calls if "PATCH" in call]

    def comment_pages(self):
        """The page numbers of the comment listings read, in order."""
        pages = []
        for call in self.fake.calls:
            endpoint = next((arg for arg in call if arg.startswith("repos/o/r/issues/7/comments?")),
                            None)
            if endpoint and "-X" not in call:
                pages.append(int(re.search(r"[?&]page=(\d+)", endpoint).group(1)))
        return pages

    def test_a_new_report_is_created_when_there_is_none(self):
        self.add_pr([entry("docs/a.md")])
        code, out, err = self.run_main("7", "--apply")
        self.assertEqual(0, code, err)
        self.assertEqual(1, len(self.bodies()))
        self.assertTrue(self.bodies()[0].startswith("## Blast radius: low"))
        self.assertEqual(1, len([c for c in self.fake.calls if "POST" in c]))

    def test_the_log_gets_one_summary_line_and_not_the_comment(self):
        head = self.add_pr([entry("docs/a.md")])
        code, out, err = self.run_main("7", "--apply")
        self.assertEqual(f"level=low profile=default head={head}\n", out)
        self.assertNotIn("Blast radius", out + err)

    def test_the_newest_report_is_updated_and_the_others_deleted(self):
        self.add_pr([entry("docs/a.md")])
        oldest = self.comment(self.report("1" * 40))
        self.comment("a human comment", login="reviewer")
        middle = self.comment(self.report("2" * 40))
        newest = self.comment(self.report("3" * 40))
        code, out, err = self.run_main("7", "--apply")
        self.assertEqual(0, code, err)
        comments = self.fake.comments[self.PR]
        self.assertIsNone(comments[oldest - 1])
        self.assertIsNone(comments[middle - 1])
        self.assertTrue(comments[newest - 1]["body"].startswith("## Blast radius: low"))
        self.assertEqual("a human comment", comments[1]["body"])
        self.assertEqual(1, len(self.patches()))
        self.assertEqual(2, len([c for c in self.fake.calls if "DELETE" in c]))
        self.assertEqual([], [c for c in self.fake.calls if "POST" in c])

    def test_comments_that_are_not_the_report_are_neither_updated_nor_deleted(self):
        self.add_pr([entry("docs/a.md")])
        forged = self.comment(self.report("1" * 40), login="mallory")
        quoted = self.comment("## Blast radius: high\n\n" + self.report().split("\n")[-1]
                              + "\n\nsome other workflow's text")
        headless = self.comment("Blast radius is fine\n\n" + self.report().split("\n")[-1])
        trailing = self.comment(self.report() + "\n\nmore text")
        before = [dict(c) for c in self.fake.comments[self.PR]]
        code, out, err = self.run_main("7", "--apply")
        self.assertEqual(0, code, err)
        after = self.fake.comments[self.PR]
        for number in (forged, quoted, headless, trailing):
            self.assertEqual(before[number - 1]["body"], after[number - 1]["body"])
        self.assertEqual([], self.patches())
        self.assertEqual([], [c for c in self.fake.calls if "DELETE" in c])
        self.assertEqual(5, len(after))  # a new report was created
        self.assertTrue(after[-1]["body"].startswith("## Blast radius: low"))

    def test_a_report_whose_line_endings_are_crlf_still_counts(self):
        self.add_pr([entry("docs/a.md")])
        number = self.comment(self.report().replace("\n", "\r\n") + "\r\n")
        self.run_main("7", "--apply")
        self.assertEqual(1, len(self.patches()))
        self.assertTrue(self.fake.comments[self.PR][number - 1]["body"].startswith("## Blast"))

    def test_comments_are_read_from_page_one_and_the_last_pages_backwards_at_most_ten_pages(self):
        self.add_pr([entry("docs/a.md")])
        self.comment("filler", login="someone")
        self.comment(self.report("1" * 40))  # on page 1: it counts, the first report lives there
        for _ in range(1498):
            self.comment("filler", login="someone")  # 1,500 comments: 15 pages of 100
        self.run_main("7", "--apply")
        # Page 1, then the last nine pages: ten in all, newest last pages first.
        self.assertEqual([1, 15, 14, 13, 12, 11, 10, 9, 8, 7], self.comment_pages())
        self.assertEqual([], [c for c in self.fake.calls if "POST" in c])
        self.assertEqual("## Blast radius: low", self.fake.comments[self.PR][1]["body"].split("\n")[0])

    def test_the_newest_report_is_the_one_updated_even_when_an_older_one_is_on_page_one(self):
        self.add_pr([entry("docs/a.md")])
        old = self.comment(self.report("1" * 40))  # page 1
        for _ in range(130):
            self.comment("filler", login="someone")
        newer = self.comment(self.report("2" * 40))  # page 2
        code, out, err = self.run_main("7", "--apply")
        self.assertEqual(0, code, err)
        comments = self.fake.comments[self.PR]
        self.assertIsNone(comments[old - 1])
        self.assertTrue(comments[newer - 1]["body"].startswith("## Blast radius: low"))
        self.assertEqual([], [c for c in self.fake.calls if "POST" in c])

    def test_not_rated_reads_the_newest_report_too(self):
        head = self.add_pr([entry("docs/a.md")])
        old = self.comment(self.report(head))  # rates the current head, but is the older one
        for _ in range(130):
            self.comment("filler", login="someone")
        newer = self.comment(self.report("2" * 40))
        self.assertEqual(0, self.run_main("7", "--not-rated")[0])
        comments = self.fake.comments[self.PR]
        self.assertEqual(pr_blast_radius.render_not_rated(head, self.rules),
                         comments[newer - 1]["body"])
        self.assertTrue(comments[old - 1]["body"].startswith("## Blast radius: normal"))

    def test_up_to_ten_pages_are_all_read(self):
        self.add_pr([entry("docs/a.md")])
        for _ in range(1000):
            self.comment("filler", login="someone")  # 10 pages
        self.run_main("7", "--apply")
        self.assertEqual([1, 10, 9, 8, 7, 6, 5, 4, 3, 2], self.comment_pages())

    def test_one_page_is_read_once_and_no_comments_still_read_page_one(self):
        self.add_pr([entry("docs/a.md")])
        self.run_main("7", "--apply")
        self.assertEqual([1], self.comment_pages())

    def test_the_comment_pages_come_from_the_comment_count_not_a_link_header(self):
        self.add_pr([entry("docs/a.md")])
        for _ in range(250):
            self.comment("filler", login="someone")
        self.run_main("7", "--apply")
        self.assertEqual([1, 3, 2], self.comment_pages())
        for call in self.fake.calls:
            if any("issues/7/comments?" in arg for arg in call):
                self.assertNotIn("-i", call)

    def test_the_comment_count_is_taken_from_the_second_pull_request_read(self):
        self.add_pr([entry("docs/a.md")])
        reads = []

        def grow(args):
            if "repos/o/r/pulls/7" in args:
                reads.append(args)
                if len(reads) == 2:  # comments arrive while the files are read
                    for _ in range(250):
                        self.comment("filler", login="someone")

        self.fake.before_call = grow
        self.run_main("7", "--apply")
        self.assertEqual([1, 3, 2], self.comment_pages())

    def test_a_comment_count_that_is_missing_or_not_a_count_exits_two_and_writes_nothing(self):
        self.add_pr([entry("docs/a.md")])
        real = self.fake

        def without_count(*args, check=True):
            result = real(*args, check=check)
            if args[:1] == ("api",) and args[1].endswith("/pulls/7"):
                answer = json.loads(result.stdout)
                answer.pop("comments")
                result.stdout = json.dumps(answer)
            return result

        with patch.object(blast_radius, "gh", without_count):
            code, out, err = self.run_main("7", "--apply")
        self.assertEqual(2, code)
        self.assertTrue(err.startswith("Error:"), err)
        self.assertEqual([], real.mutations())
        for value in (None, "3", -1, 1.5, True):
            real.pull_requests[7]["comments"] = value
            self.assertEqual(2, self.run_main("7", "--apply")[0], repr(value))
            self.assertEqual([], real.mutations())

    def test_a_report_on_a_late_page_is_found(self):
        self.add_pr([entry("docs/a.md")])
        for _ in range(700):
            self.comment("filler", login="someone")
        found = self.comment(self.report())
        for _ in range(100):
            self.comment("filler", login="someone")
        code, out, err = self.run_main("7", "--apply")
        self.assertEqual(0, code, err)
        self.assertTrue(self.fake.comments[self.PR][found - 1]["body"].startswith(
            "## Blast radius: low"))
        self.assertEqual([], [c for c in self.fake.calls if "POST" in c])

    def test_apply_and_not_rated_exit_one_outside_github_actions(self):
        self.add_pr([entry("docs/a.md")])
        for value in (None, "false", "True", "1", ""):
            if value is None:
                del os.environ["GITHUB_ACTIONS"]
            else:
                os.environ["GITHUB_ACTIONS"] = value
            for option in ("--apply", "--not-rated"):
                code, out, err = self.run_main("7", option)
                self.assertEqual(1, code, (value, option))
                self.assertIn("only CI writes", err)
        self.assertEqual([], self.fake.calls)

    def test_a_failed_update_writes_the_not_rated_form_and_exits_two(self):
        head = self.add_pr([entry("docs/a.md")])
        number = self.comment(self.report("1" * 40))
        failures = []

        def fail_first_patch(args):
            if "PATCH" in args:
                failures.append(args)
                return len(failures) == 1
            return False

        self.fake.fail_on = fail_first_patch
        code, out, err = self.run_main("7", "--apply")
        self.assertEqual(2, code)
        self.assertTrue(err.startswith("Error:"), err)
        self.assertEqual(pr_blast_radius.render_not_rated(head, self.rules),
                         self.fake.comments[self.PR][number - 1]["body"])

    def test_a_failure_to_write_the_not_rated_form_still_exits_two(self):
        self.add_pr([entry("docs/a.md")])
        self.comment(self.report("1" * 40))
        self.fake.fail_on = lambda args: "PATCH" in args
        self.assertEqual(2, self.run_main("7", "--apply")[0])

    def test_a_failed_create_exits_two(self):
        self.add_pr([entry("docs/a.md")])
        self.fake.fail_on = lambda args: "POST" in args
        self.assertEqual(2, self.run_main("7", "--apply")[0])
        self.assertEqual([], self.bodies())

    def test_a_failed_read_of_the_comments_exits_two_and_writes_nothing(self):
        self.add_pr([entry("docs/a.md")])
        self.fake.fail_on = lambda args: any("issues/7/comments" in arg for arg in args)
        self.assertEqual(2, self.run_main("7", "--apply")[0])
        self.assertEqual([], self.fake.mutations())

    def test_a_failed_delete_of_an_old_duplicate_exits_two_and_keeps_the_rated_text(self):
        self.add_pr([entry("docs/a.md")])
        self.comment(self.report("1" * 40))
        newest = self.comment(self.report("2" * 40))
        self.fake.fail_on = lambda args: "DELETE" in args
        code, out, err = self.run_main("7", "--apply")
        self.assertEqual(2, code)
        self.assertTrue(err.startswith("Error:"), err)
        body = self.fake.comments[self.PR][newest - 1]["body"]
        self.assertTrue(body.startswith("## Blast radius: low"), body)
        self.assertNotIn("not rated", body)

    def test_a_failed_quota_read_exits_two_and_writes_nothing(self):
        self.add_pr([entry("docs/a.md")])
        self.fake.fail_on = lambda args: "rate_limit" in args
        code, out, err = self.run_main("7", "--apply")
        self.assertEqual(2, code)
        self.assertTrue(err.startswith("Error:"), err)
        self.assertEqual([], self.fake.mutations())

    def test_a_malformed_quota_answer_exits_two_and_writes_nothing(self):
        self.add_pr([entry("docs/a.md")])
        self.fake.rate_limit = {}  # the answer has no `core` resource
        code, out, err = self.run_main("7", "--apply")
        self.assertEqual(2, code)
        self.assertTrue(err.startswith("Error:"), err)
        self.assertEqual([], self.fake.mutations())

    def test_a_failed_second_pull_request_read_exits_two_and_writes_nothing(self):
        self.add_pr([entry("docs/a.md")])
        reads = []

        def fail_second(args):
            if "repos/o/r/pulls/7" in args:
                reads.append(args)
                return len(reads) == 2
            return False

        self.fake.fail_on = fail_second
        code, out, err = self.run_main("7", "--apply")
        self.assertEqual(2, code)
        self.assertTrue(err.startswith("Error:"), err)
        self.assertEqual([], self.fake.mutations())

    def test_a_report_that_already_has_the_new_text_is_not_written_again(self):
        head = self.add_pr([entry("docs/a.md")])
        self.run_main("7", "--apply")
        self.fake.calls.clear()
        code, out, err = self.run_main("7", "--apply")
        self.assertEqual(0, code, err)
        self.assertEqual([], self.fake.mutations())
        self.assertIn(f"head={head}", out)

    def test_an_equal_newest_report_still_has_its_duplicates_deleted(self):
        self.add_pr([entry("docs/a.md")])
        text = self.run_main("7")[1].rstrip("\n")  # without --apply the comment is printed
        old = self.comment(self.report("1" * 40))
        self.comment(text)
        code, out, err = self.run_main("7", "--apply")
        self.assertEqual(0, code, err)
        self.assertEqual([], self.patches())
        self.assertEqual(1, len([c for c in self.fake.calls if "DELETE" in c]))
        self.assertIsNone(self.fake.comments[self.PR][old - 1])

    def test_not_rated_replaces_a_report_of_another_head(self):
        head = self.add_pr([entry("docs/a.md")])
        number = self.comment(self.report("1" * 40))
        code, out, err = self.run_main("7", "--not-rated")
        self.assertEqual(0, code, err)
        self.assertEqual(pr_blast_radius.render_not_rated(head, self.rules),
                         self.fake.comments[self.PR][number - 1]["body"])
        self.assertEqual("pulls/7", self.endpoints()[0])
        self.assertNotIn("pulls/7/files", self.endpoints())

    def test_not_rated_skips_when_the_report_already_rates_the_current_head(self):
        head = self.add_pr([entry("docs/a.md")])
        number = self.comment(self.report(head))
        code, out, err = self.run_main("7", "--not-rated")
        self.assertEqual(0, code, err)
        self.assertEqual([], self.fake.mutations())
        self.assertTrue(self.fake.comments[self.PR][number - 1]["body"].startswith(
            "## Blast radius: normal"))

    def test_not_rated_without_a_report_writes_nothing(self):
        self.add_pr([entry("docs/a.md")])
        self.comment("a human comment", login="reviewer")
        self.assertEqual(0, self.run_main("7", "--not-rated")[0])
        self.assertEqual([], self.fake.mutations())

    def test_not_rated_ignores_a_marker_comment_by_someone_else(self):
        head = self.add_pr([entry("docs/a.md")])
        self.comment(self.report("1" * 40), login="mallory")
        self.assertEqual(0, self.run_main("7", "--not-rated")[0])
        self.assertEqual([], self.fake.mutations())


# -- overlaps (T021, T022) ----------------------------------------------------------------------

LINES_10_12 = "@@ -10,3 +10,3 @@\n-a\n-b\n-c\n+d\n+e\n+f"
LINES_40_41 = "@@ -40,2 +40,2 @@\n-a\n-b\n+c\n+d"
LINES_300_301 = "@@ -300,2 +300,2 @@\n-a\n-b\n+c\n+d"
UNREADABLE = "Overlaps not checked: GitHub could not be read."
BUDGET_LOW = "Overlaps not checked: the API budget is low."
TOO_MANY = "Overlaps not checked: too many open issues."
FEATURE_DIR = "specs/900-example"


def phase_issue(feature=FEATURE_DIR, key="phase-1"):
    return f"Phase\n\n{roadmap_issues.phase_marker(feature, key)}\n"


class OverlapTestCase(RunTestCase):
    def setUp(self):
        super().setUp()
        for name in ("src/x.py", "src/y.py"):
            (self.root / name).parent.mkdir(exist_ok=True)
            (self.root / name).write_text("", encoding="utf-8")
        subprocess.run(["git", "-C", str(self.root), "add", "-A"], check=True, capture_output=True,
                       env=GIT_ENV)

    def other(self, number, files=(), **options):
        self.fake.add_pull_request(number, "Other", files=list(files), **options)

    def comment_text(self):
        code, out, err = self.run_main("7")
        self.assertEqual(0, code, err)
        return out

    def line(self, text, start):
        found = [line for line in text.split("\n") if line.startswith(start)]
        self.assertEqual(1, len(found), (start, text))
        return found[0]

    def overlaps(self, text=None):
        return self.line(text or self.comment_text(), "- Overlaps: ")

    def compared(self, text=None):
        return self.line(text or self.comment_text(), "- Compared: ")


class OtherPullRequestsTest(OverlapTestCase):
    def test_other_pull_requests_are_read_with_one_page_of_thirty_one_and_this_one_left_out(self):
        self.add_pr([entry("src/x.py", patch=LINES_10_12)])
        for number in range(100, 135):
            self.other(number, [entry("src/y.py")])
        text = self.comment_text()
        listing = [call for call in self.fake.calls
                   if any(re.search(r"/pulls\?state=open", arg) for arg in call)]
        self.assertEqual(1, len(listing))
        self.assertIn("per_page=31", " ".join(listing[0]))
        files_read = {name for name in self.endpoints()
                      if re.fullmatch(r"pulls/\d+/files", name)} - {"pulls/7/files"}
        self.assertEqual({f"pulls/{n}/files" for n in range(105, 135)}, files_read)
        self.assertIn("30 pull requests", self.compared(text))
        self.assertIn("older open pull requests may not be compared", self.compared(text))

    def test_this_pull_request_is_not_compared_with_itself(self):
        self.add_pr([entry("src/x.py", patch=LINES_10_12)])
        text = self.comment_text()
        self.assertEqual("- Overlaps: none",
                         self.overlaps(text))
        self.assertIn("0 pull requests", self.compared(text))

    def test_a_short_page_does_not_say_older_pull_requests_may_be_missing(self):
        self.add_pr([entry("src/x.py")])
        self.other(8, [entry("src/y.py")])
        self.assertNotIn("older", self.compared())

    def test_a_pull_request_whose_one_file_page_is_full_is_skipped_and_counted(self):
        self.add_pr([entry("src/x.py", patch=LINES_10_12)])
        self.other(8, [entry(f"docs/f{n}.md") for n in range(100)] + [entry("src/x.py")])
        self.other(9, [entry("src/x.py", patch=LINES_10_12)])
        text = self.comment_text()
        self.assertEqual("- Overlaps: PR #9 changes the same lines in `src/x.py` (10-12): "
                         "don't work on both at once", self.overlaps(text))
        self.assertEqual("- Compared: 1 pull request, 0 issues and 0 features in progress "
                         "(0 name no files; 1 pull request not compared; skipped 0 from outside "
                         "contributors)", self.compared(text))
        files_page = [call for call in self.fake.calls if "pulls/8/files" in " ".join(call)]
        self.assertIn("per_page=100", " ".join(files_page[0]))

    def test_pull_requests_become_items_with_old_side_ranges_and_sort_by_number(self):
        self.add_pr([entry("src/x.py", patch=LINES_10_12)])
        self.other(10, [entry("src/x.py", patch=LINES_10_12)])
        self.other(9, [entry("src/x.py", patch=LINES_10_12)])
        self.other(11, [entry("src/x.py", patch=LINES_40_41)])
        self.other(12, [entry("src/x.py", patch=LINES_300_301)])
        self.other(13, [entry("src/x.py", status="renamed", filename="src/new.py",
                              previous_filename="src/x.py", patch=LINES_10_12)])
        text = self.comment_text()
        same = "PR #{} changes the same lines in `src/x.py` (10-12): don't work on both at once"
        self.assertEqual(
            "- Overlaps: " + "; ".join([
                same.format(9), same.format(10), same.format(13),
                "PR #11 changes nearby lines in `src/x.py` (40-41): do one after the other",
                "PR #12 changes the same file `src/x.py`: fine in parallel, expect merge conflicts",
            ]), self.overlaps(text))

    def test_a_file_without_a_patch_is_a_whole_file_citation(self):
        self.add_pr([entry("src/x.py", patch=LINES_10_12)])
        self.other(8, [{"filename": "src/x.py", "status": "modified"}])
        self.assertEqual("- Overlaps: PR #8 changes the same file `src/x.py`: fine in parallel, "
                         "expect merge conflicts", self.overlaps())

    def test_a_copied_file_is_cited_at_its_new_path_and_not_its_source(self):
        self.add_pr([entry("src/y.py", status="copied", previous_filename="src/x.py",
                           patch=LINES_10_12)])
        self.other(8, [entry("src/x.py", patch=LINES_10_12)])
        self.assertEqual("- Overlaps: none", self.overlaps())

    def test_a_renamed_file_is_cited_at_its_previous_path(self):
        self.add_pr([entry("src/y.py", status="renamed", previous_filename="src/x.py",
                           patch=LINES_10_12)])
        self.other(8, [entry("src/x.py", patch=LINES_10_12)])
        self.assertIn("PR #8 changes the same lines in `src/x.py` (10-12)", self.overlaps())

    def test_the_same_file_with_an_unsafe_name_reads_one_whose_name_cannot_be_shown(self):
        bad = "src/we ird.py"
        self.add_pr([entry(bad, patch=LINES_10_12)])
        self.other(8, [{"filename": bad, "status": "modified"}])
        self.assertEqual("- Overlaps: PR #8 changes the same file, one whose name cannot be shown: "
                         "fine in parallel, expect merge conflicts", self.overlaps())

    def test_an_incomplete_file_list_is_not_compared(self):
        self.add_pr([entry("src/x.py")], changed_files=2)
        self.other(8, [entry("src/x.py")])
        code, out, err = self.run_main("7")
        self.assertEqual(0, code, err)
        self.assertEqual(f"- Overlaps: {UNREADABLE}", self.line(out, "- Overlaps: "))
        self.assertNotIn("- Compared:", out)
        self.assertNotIn("pulls", self.endpoints())

    def test_the_rating_is_worked_out_before_the_overlaps_are_read(self):
        self.add_pr([entry("docs/a.md")])
        order = []
        real_rate = pr_blast_radius.rate

        def spy(*args, **options):
            order.append("rate")
            return real_rate(*args, **options)

        self.fake.before_call = lambda args: order.append("list") if any(
            "/pulls?state=open" in arg for arg in args) else None
        with patch.object(pr_blast_radius, "rate", spy):
            self.run_main("7")
        self.assertEqual(["rate", "list"], order)

    def test_a_base_branch_that_is_missing_is_a_read_error(self):
        self.add_pr([entry("docs/a.md")], base_ref=None)
        code, out, err = self.run_main("7")
        self.assertEqual(0, code, err)
        self.assertEqual(f"- Overlaps: {UNREADABLE}", self.line(out, "- Overlaps: "))
        self.assertNotIn("pulls", self.endpoints())

    def test_a_base_branch_that_is_not_text_is_a_read_error(self):
        self.add_pr([entry("docs/a.md")], base_ref=5)
        self.assertEqual(f"- Overlaps: {UNREADABLE}", self.overlaps())

    def test_no_overlap_and_nothing_compared_read_differently(self):
        self.add_pr([entry("src/x.py", patch=LINES_10_12)])
        self.other(8, [entry("src/y.py")])
        text = self.comment_text()
        self.assertEqual("- Overlaps: none", self.overlaps(text))
        self.assertIn("1 pull request", self.compared(text))
        self.fake.pull_requests[8]["files"] = []
        text = self.comment_text()
        self.assertEqual("- Overlaps: none",
                         self.overlaps(text))
        self.assertIn("(1 names no files;", self.compared(text))

    def test_a_pull_request_that_changes_no_files_has_no_overlap_and_reads_nothing(self):
        self.add_pr([])
        self.other(8, [entry("src/y.py")])
        text = self.comment_text()
        self.assertEqual("- Overlaps: none", self.overlaps(text))
        self.assertEqual("- Compared: 0 pull requests, 0 issues and 0 features in progress "
                         "(0 name no files; 0 pull requests not compared; skipped 0 from outside "
                         "contributors)", self.compared(text))
        self.assertNotIn("pulls", self.endpoints())

    def test_at_most_twenty_lines_are_shown_then_the_rest_are_counted(self):
        self.add_pr([entry("src/x.py", patch=LINES_10_12)])
        for number in range(100, 123):
            self.other(number, [entry("src/x.py", patch=LINES_10_12)])
        text = self.overlaps()
        self.assertEqual(20, text.count("changes the same lines"))
        self.assertTrue(text.endswith("; and 3 more"), text)

    def test_exactly_twenty_lines_have_no_more_note(self):
        self.add_pr([entry("src/x.py", patch=LINES_10_12)])
        for number in range(100, 120):
            self.other(number, [entry("src/x.py", patch=LINES_10_12)])
        self.assertNotIn("more", self.overlaps())

    def test_an_unsafe_name_in_an_overlap_line_is_not_shown(self):
        bad = "src/we ird`[x](y)@team#1.py"
        self.add_pr([entry(bad, patch=LINES_10_12)])
        self.other(8, [entry(bad, patch=LINES_10_12)])
        text = self.comment_text()
        self.assertIn("PR #8 changes the same lines in a file whose name cannot be shown (10-12)",
                      text)
        self.assertNotIn("irdx", text.replace(" ", ""))
        self.assertNotIn("@team", text)

    def test_the_overlap_line_is_one_line_of_the_comment(self):
        self.add_pr([entry("src/x.py", patch=LINES_10_12)])
        self.other(8, [entry("src/x.py", patch=LINES_10_12)])
        lines = self.comment_text().split("\n")
        self.assertEqual(["- Review profile: implementation"], [
            line for line in lines if line.startswith("- Review profile")])
        index = lines.index("- Review profile: implementation")
        self.assertTrue(lines[index + 1].startswith("- Overlaps: "))
        self.assertTrue(lines[index + 2].startswith("- Compared: "))


class IssuesAndFeaturesTest(OverlapTestCase):
    def setUp(self):
        super().setUp()
        (self.root / FEATURE_DIR).mkdir(parents=True)
        (self.root / FEATURE_DIR / "tasks.md").write_text("- [ ] T001 `src/y.py`\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(self.root), "add", "-A"], check=True, capture_output=True,
                       env=GIT_ENV)
        subprocess.run(["git", "-C", str(self.root), "-c", "user.name=t", "-c", "user.email=t@e.com",
                        "-c", "commit.gpgsign=false", "commit", "-q", "-m", "more"],
                       check=True, capture_output=True, env=GIT_ENV)
        subprocess.run(["git", "-C", str(self.root), "update-ref", "refs/remotes/origin/main",
                        "HEAD"], check=True, capture_output=True, env=GIT_ENV)

    def test_typed_issues_and_features_overlap_in_their_003_class(self):
        self.add_pr([entry("src/x.py", patch=LINES_10_12), entry("src/y.py", patch=LINES_10_12)])
        self.fake.add_issue(20, "touches `src/x.py:11-14`", title="FIX: thing")
        self.fake.add_issue(30, phase_issue(), title="Phase 1: x")
        text = self.comment_text()
        self.assertEqual(
            "- Overlaps: #20 changes the same lines in `src/x.py` (11-14): don't work on both at once"
            "; specs/900-example changes the same file `src/y.py`: fine in parallel, expect merge "
            "conflicts", self.overlaps(text))
        self.assertEqual("- Compared: 0 pull requests, 1 issue and 1 feature in progress "
                         "(0 name no files; 0 pull requests not compared; skipped 0 from outside "
                         "contributors)", self.compared(text))

    def test_issues_from_outside_contributors_are_skipped_and_counted(self):
        self.add_pr([entry("src/x.py")])
        self.fake.add_issue(20, "`src/x.py`", title="FIX: thing", author="out",
                            author_association="NONE")
        text = self.comment_text()
        self.assertEqual("- Overlaps: none",
                         self.overlaps(text))
        self.assertIn("skipped 1 from outside contributors", self.compared(text))

    def test_a_same_repository_issue_branch_leaves_out_its_own_issue(self):
        self.add_pr([entry("src/x.py", patch=LINES_10_12)], head_ref="20-fix-thing")
        self.fake.add_issue(20, "touches `src/x.py:11-14`", title="FIX: thing")
        self.fake.add_issue(21, "touches `src/x.py:11-14`", title="FIX: other")
        text = self.comment_text()
        self.assertIn("- Overlaps: #21 changes", self.overlaps(text))
        self.assertNotIn("#20", text)
        self.assertIn("1 issue", self.compared(text))

    def test_a_same_repository_phase_branch_leaves_out_its_feature(self):
        self.add_pr([entry("src/y.py", patch=LINES_10_12)], head_ref="31-phase-2-overlaps")
        self.fake.add_issue(30, phase_issue(key="phase-1"), title="Phase 1: x")
        self.fake.add_issue(31, phase_issue(key="phase-2"), title="Phase 2: y")
        text = self.comment_text()
        self.assertNotIn(FEATURE_DIR, text)
        self.assertEqual("- Overlaps: none",
                         self.overlaps(text))
        self.assertIn("0 features", self.compared(text))

    def test_a_fork_phase_branch_leaves_out_no_feature(self):
        self.add_pr([entry("src/y.py", patch=LINES_10_12)], head_ref="30-phase-1-x",
                    head_repo="mallory/r")
        self.fake.add_issue(30, phase_issue(), title="Phase 1: x")
        self.assertIn(FEATURE_DIR, self.overlaps())

    def test_a_fork_issue_branch_leaves_out_no_issue(self):
        self.add_pr([entry("src/x.py", patch=LINES_10_12)], head_ref="31-fix-thing",
                    head_repo="mallory/r")
        self.fake.add_issue(31, "touches `src/x.py:11-14`", title="FIX: thing")
        self.assertIn("#31", self.overlaps())

    def test_a_branch_that_names_no_issue_leaves_out_nothing(self):
        self.add_pr([entry("src/x.py", patch=LINES_10_12)], head_ref="topic")
        self.fake.add_issue(21, "touches `src/x.py:11-14`", title="FIX: other")
        self.assertIn("#21", self.overlaps())

    def test_the_repository_name_of_a_fork_is_compared_exactly(self):
        self.add_pr([entry("src/x.py", patch=LINES_10_12)], head_ref="21-fix-other",
                    head_repo="o/r-fork")
        self.fake.add_issue(21, "touches `src/x.py:11-14`", title="FIX: other")
        self.assertIn("#21", self.overlaps())


class OverlapFailureTest(OverlapTestCase):
    def assert_unchecked(self, phrase, level="low"):
        code, out, err = self.run_main("7")
        self.assertEqual(0, code, err)
        self.assertTrue(out.startswith(f"## Blast radius: {level}\n"), out)
        self.assertEqual(f"- Overlaps: {phrase}", self.line(out, "- Overlaps: "))
        self.assertNotIn("- Compared:", out)
        return out

    def test_a_read_error_gives_its_phrase_and_keeps_the_level(self):
        self.add_pr([entry("docs/a.md")])
        self.fake.fail_on = lambda args: any("/pulls?state=open" in arg for arg in args)
        self.assert_unchecked(UNREADABLE)

    def test_an_error_text_from_github_does_not_reach_the_comment(self):
        self.add_pr([entry("docs/a.md")])
        self.fake.fail_on = lambda args: any("/pulls?state=open" in arg for arg in args)
        out = self.assert_unchecked(UNREADABLE)
        self.assertNotIn("simulated failure", out)

    def test_a_file_read_error_of_another_pull_request_gives_the_same_phrase(self):
        self.add_pr([entry("docs/a.md")])
        self.other(8, [entry("src/x.py")])
        self.fake.fail_on = lambda args: any("pulls/8/files" in arg for arg in args)
        self.assert_unchecked(UNREADABLE)

    def test_an_answer_that_is_not_understood_gives_the_same_phrase(self):
        self.add_pr([entry("docs/a.md")])
        self.other(8, [{"status": "modified"}])  # a file without a name
        self.assert_unchecked(UNREADABLE)

    def test_a_core_quota_below_three_hundred_skips_the_overlaps_and_not_the_level(self):
        self.add_pr([entry("docs/a.md")])
        self.fake.rate_limit["core"] = 299
        self.assert_unchecked(BUDGET_LOW)
        self.assertNotIn("/pulls?state=open", " ".join(self.endpoints()))

    def test_exactly_three_hundred_still_checks_the_overlaps(self):
        self.add_pr([entry("docs/a.md")])
        self.fake.rate_limit["core"] = 300
        self.assertIn("- Overlaps: none\n- Compared:", self.comment_text())

    def test_the_quota_is_read_again_before_the_overlaps(self):
        self.add_pr([entry("docs/a.md")])
        reads = []

        def drain(args):
            if "rate_limit" in args:
                reads.append(args)
                if len(reads) == 2:
                    self.fake.rate_limit["core"] = 250

        self.fake.before_call = drain
        self.assert_unchecked(BUDGET_LOW)

    def test_a_core_quota_below_one_hundred_says_the_budget_is_low_twice_over(self):
        self.add_pr([entry("docs/a.md")])
        self.fake.rate_limit["core"] = 99
        out = self.assert_unchecked(BUDGET_LOW, level="high")
        self.assertIn("High: the API budget is low, so the files were not read.", out)

    def test_a_failed_quota_read_before_the_overlaps_gives_the_read_phrase(self):
        self.add_pr([entry("docs/a.md")])
        reads = []

        def fail_second(args):
            if "rate_limit" in args:
                reads.append(args)

        self.fake.before_call = fail_second
        self.fake.fail_on = lambda args: "rate_limit" in args and len(reads) == 2
        self.assert_unchecked(UNREADABLE)

    def test_a_graphql_quota_below_three_hundred_stops_before_the_feature_queries(self):
        (self.root / FEATURE_DIR).mkdir(parents=True)
        (self.root / FEATURE_DIR / "tasks.md").write_text("- [ ] T001 `docs/a.md`\n", encoding="utf-8")
        for command in (["add", "-A"], ["-c", "user.name=t", "-c", "user.email=t@e.com",
                                        "-c", "commit.gpgsign=false", "commit", "-q", "-m", "m"],
                        ["update-ref", "refs/remotes/origin/main", "HEAD"]):
            subprocess.run(["git", "-C", str(self.root), *command], check=True,
                           capture_output=True, env=GIT_ENV)
        self.add_pr([entry("docs/a.md")])
        self.fake.add_issue(30, phase_issue(), title="Phase 1: x")
        self.fake.rate_limit["graphql"] = 299
        self.assert_unchecked(BUDGET_LOW)
        self.assertFalse([call for call in self.fake.calls if "graphql" in call])

    def test_the_core_quota_is_checked_again_before_the_feature_reads(self):
        (self.root / FEATURE_DIR).mkdir(parents=True)
        (self.root / FEATURE_DIR / "tasks.md").write_text("- [ ] T001 `docs/a.md`\n",
                                                          encoding="utf-8")
        for command in (["add", "-A"], ["-c", "user.name=t", "-c", "user.email=t@e.com",
                                        "-c", "commit.gpgsign=false", "commit", "-q", "-m", "m"],
                        ["update-ref", "refs/remotes/origin/main", "HEAD"]):
            subprocess.run(["git", "-C", str(self.root), *command], check=True,
                           capture_output=True, env=GIT_ENV)
        self.add_pr([entry("docs/a.md")])
        self.fake.add_issue(30, phase_issue(), title="Phase 1: x")
        reads = []

        def drain(args):
            if "rate_limit" in args:
                reads.append(args)
                if len(reads) == 3:  # start, before the overlaps, before the features
                    self.fake.rate_limit["core"] = 250

        self.fake.before_call = drain
        self.assert_unchecked(BUDGET_LOW)
        self.assertFalse([call for call in self.fake.calls if "graphql" in call])

    def test_a_low_graphql_quota_does_not_matter_without_features(self):
        self.add_pr([entry("docs/a.md")])
        self.fake.rate_limit["graphql"] = 0
        self.assertIn("- Overlaps: none\n- Compared:", self.comment_text())

    def test_more_than_ten_issue_pages_say_there_are_too_many_open_issues(self):
        self.add_pr([entry("docs/a.md")])
        for number in range(100, 1102):
            self.fake.add_issue(number, "a question", title="Question")
        self.assert_unchecked(TOO_MANY)

    def test_exactly_ten_issue_pages_are_read(self):
        self.add_pr([entry("docs/a.md")])
        for number in range(100, 1099):  # with the pull request, exactly 1,000 entries
            self.fake.add_issue(number, "a question", title="Question")
        self.assertIn("- Overlaps: none\n- Compared:", self.comment_text())

    def test_no_text_from_githubs_answers_reaches_the_comment(self):
        evil = "<!-- x --> @team #99 [a](b) `c`"
        self.add_pr([entry("src/x.py", patch=LINES_10_12)], head_ref="topic")
        self.fake.pull_requests[7]["title"] = evil
        self.other(8, [entry("src/x.py", patch=LINES_10_12)], head_ref=evil)
        self.fake.pull_requests[8]["title"] = evil
        self.fake.pull_requests[8]["user"] = {"login": evil}
        self.fake.add_issue(20, "touches `src/x.py:11-14`", title=f"FIX: {evil}")
        out = self.comment_text()
        for fragment in ("@team", "#99", "[a](b)", "<!-- x"):
            self.assertNotIn(fragment, out)

    def test_overlap_failures_never_change_the_level(self):
        self.add_pr([entry("docs/a.md")])
        _, ok, _ = self.run_main("7")
        self.fake.fail_on = lambda args: any("/pulls?state=open" in arg for arg in args)
        _, failed, _ = self.run_main("7")
        first = lambda text: text.split("\n")[0]
        self.assertEqual(first(ok), first(failed))

    def test_the_failure_detail_goes_to_the_log_only(self):
        self.add_pr([entry("docs/a.md")])
        self.fake.fail_on = lambda args: any("/pulls?state=open" in arg for arg in args)
        _, out, err = self.run_main("7")
        self.assertIn("simulated failure", err)
        self.assertNotIn("simulated failure", out)


if __name__ == "__main__":
    unittest.main()
