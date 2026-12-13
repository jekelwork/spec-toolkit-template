import base64
import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import tomllib
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))

import blast_radius  # noqa: E402
from blast_radius import Citation  # noqa: E402
import fake_github  # noqa: E402,F401
from fake_github import API, FakeGitHub  # noqa: E402
import roadmap_issues  # noqa: E402


def make_repo(files):
    """A temporary Git repository tracking `files` (path -> text); returns its Path."""
    directory = tempfile.TemporaryDirectory()
    root = Path(directory.name)
    git(root, "init", "-q", "-b", "main")
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    git(root, "add", "-A")
    return root, directory


def git(root, *args):
    subprocess.run(["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@example.com",
                    "-c", "commit.gpgsign=false", *args], check=True, capture_output=True)


def set_origin_main(root):
    """Commit the repository and point `refs/remotes/origin/main` at it, as `git fetch` would."""
    git(root, "commit", "-q", "-m", "init")
    git(root, "update-ref", "refs/remotes/origin/main", "HEAD")


def gh_json(fake, *args):
    return json.loads(fake(*args, check=False).stdout)


class FakeGitHubReadsTest(unittest.TestCase):
    """The reads blast_radius.py makes, as the fake answers them."""

    def test_open_listing_includes_pull_requests_and_skips_closed_issues(self):
        fake = FakeGitHub()
        fake.add_issue(1, "open issue")
        fake.add_issue(2, "closed issue", state="closed")
        fake.add_pull_request(3, "a pull request")
        result = fake("api", "--paginate", f"{API}/issues?state=open&per_page=100")
        numbers = [item["number"] for item in json.loads(result.stdout)]
        self.assertEqual(numbers, [1, 3])

    def test_open_listing_is_paginated(self):
        fake = FakeGitHub()
        fake.page_size = 2
        for number in range(1, 6):
            fake.add_issue(number, "body")
        result = fake("api", "--paginate", "--jq", ".[].number",
                      f"{API}/issues?state=open&per_page=100")
        self.assertEqual(result.stdout.split(), ["1", "2", "3", "4", "5"])

    def test_linked_branches_of_an_issue(self):
        fake = FakeGitHub()
        fake.add_issue(7, "phase")
        fake.linked_branches[7] = ["7-phase-1-x", "7-phase-1-y"]
        query = "query($owner: String!, $name: String!, $number: Int!) { linkedBranches }"
        data = gh_json(fake, "api", "graphql", "-f", f"query={query}", "-f", "owner=o",
                       "-f", "name=r", "-F", "number=7")
        nodes = data["data"]["repository"]["issue"]["linkedBranches"]["nodes"]
        self.assertEqual([node["ref"]["name"] for node in nodes], ["7-phase-1-x", "7-phase-1-y"])

    def test_linked_branches_default_to_none(self):
        fake = FakeGitHub()
        fake.add_issue(7, "phase")
        query = "query($owner: String!, $name: String!, $number: Int!) { linkedBranches }"
        data = gh_json(fake, "api", "graphql", "-f", f"query={query}", "-f", "owner=o",
                       "-f", "name=r", "-F", "number=7")
        self.assertEqual(data["data"]["repository"]["issue"]["linkedBranches"]["nodes"], [])

    def test_contents_api_returns_base64_content(self):
        fake = FakeGitHub()
        fake.files[("topic", "specs/x/tasks.md")] = "- [ ] T001 `a.py`\n"
        data = gh_json(fake, "api", f"{API}/contents/specs/x/tasks.md?ref=topic")
        self.assertEqual(data["encoding"], "base64")
        self.assertEqual(base64.b64decode(data["content"]).decode(), "- [ ] T001 `a.py`\n")

    def test_contents_api_answers_404_for_a_missing_file(self):
        fake = FakeGitHub()
        result = fake("api", f"{API}/contents/specs/x/tasks.md?ref=topic", check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("404", result.stderr)

    def test_before_call_hook_sees_every_call_and_can_change_the_state(self):
        fake = FakeGitHub()
        fake.add_issue(1, "old")
        seen = []

        def edit_in_the_meantime(args):
            seen.append(args)
            fake.issues[1]["body"] = "new"

        fake.before_call = edit_in_the_meantime
        answer = json.loads(fake("api", f"{API}/issues/1").stdout)
        self.assertEqual((answer["body"], len(seen)), ("new", 1))

    def test_unauthenticated_switch_fails_every_read(self):
        fake = FakeGitHub()
        fake.add_issue(1, "body")
        fake.unauthenticated = True
        for args in (
            ("api", "--paginate", f"{API}/issues?state=open&per_page=100"),
            ("api", f"{API}/contents/a.md?ref=topic"),
            ("api", "graphql", "-f", "query=query { linkedBranches }", "-F", "number=1"),
        ):
            result = fake(*args, check=False)
            self.assertNotEqual(result.returncode, 0, args)
            self.assertIn("gh auth login", result.stderr)


class CitationTest(unittest.TestCase):
    def setUp(self):
        root, self.directory = make_repo({
            "scripts/tool.py": "",
            "docs/README.md": "",
            "scripts/README.md": "",
            "config/settings.json": "",
            "LICENSE": "",
            "Makefile": "",
        })
        self.addCleanup(self.directory.cleanup)
        self.tracked = blast_radius.tracked_files(root)

    def cite(self, text):
        return blast_radius.extract_citations(text, self.tracked)

    def test_tracked_files_come_from_git(self):
        self.assertIn("scripts/tool.py", self.tracked)
        self.assertNotIn("scripts/other.py", self.tracked)

    def test_path_forms_in_backticks_links_and_plain_text(self):
        self.assertEqual(self.cite("Change `scripts/tool.py`."), [Citation("scripts/tool.py", None, None)])
        self.assertEqual(self.cite("See [the tool](scripts/tool.py:10)"),
                         [Citation("scripts/tool.py", 10, 10)])
        self.assertEqual(self.cite("edit scripts/tool.py:10-20, then"),
                         [Citation("scripts/tool.py", 10, 20)])

    def test_a_single_line_has_equal_start_and_end(self):
        [citation] = self.cite("scripts/tool.py:7")
        self.assertEqual((citation.start, citation.end), (7, 7))

    def test_a_range_wider_than_forty_lines_is_a_whole_file_citation(self):
        self.assertEqual(self.cite("scripts/tool.py:1-40"), [Citation("scripts/tool.py", 1, 40)])
        self.assertEqual(self.cite("scripts/tool.py:1-41"), [Citation("scripts/tool.py", None, None)])

    def test_bare_basename_counts_only_when_one_tracked_file_has_it(self):
        self.assertEqual(self.cite("fix tool.py"), [Citation("scripts/tool.py", None, None)])
        self.assertEqual(self.cite("update README.md"), [])

    def test_a_bare_name_resolves_to_a_file_two_folders_deep(self):
        root, directory = make_repo({"a/b/c.py": ""})
        self.addCleanup(directory.cleanup)
        tracked = blast_radius.tracked_files(root)
        self.assertEqual(blast_radius.extract_citations("fix c.py", tracked),
                         [Citation("a/b/c.py", None, None)])
        self.assertEqual(blast_radius.extract_citations("fix c.py:3-5", tracked),
                         [Citation("a/b/c.py", 3, 5)])

    def test_a_non_ascii_tracked_path_is_listed_unquoted(self):
        # No global or system Git configuration: the test does not depend on the developer's setup.
        with patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}):
            root, directory = make_repo({"donn\u00e9es/x.sql": "", "scripts/a.py": ""})
            self.addCleanup(directory.cleanup)
            tracked = blast_radius.tracked_files(root)
        self.assertEqual(sorted(tracked), ["donn\u00e9es/x.sql", "scripts/a.py"])

    def test_a_tracked_path_with_an_unsafe_character_is_dropped(self):
        with patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}):
            root, directory = make_repo({"scripts/a.py": "", "scripts/b\x1b[31m.py": "",
                                         "scripts/c\u202e.py": "", "bad\nname.py": ""})
            self.addCleanup(directory.cleanup)
            tracked = blast_radius.tracked_files(root)
        self.assertEqual(tracked, ["scripts/a.py"])
        self.assertEqual(blast_radius.extract_citations("b\x1b[31m.py", tracked), [])

    def test_a_tracked_path_that_is_not_utf8_does_not_crash_the_listing(self):
        with patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}):
            root, directory = make_repo({"scripts/a.py": ""})
            self.addCleanup(directory.cleanup)
            blob = subprocess.run(["git", "-C", str(root), "hash-object", "-w", "--stdin"],
                                  input=b"x", capture_output=True, check=True).stdout.decode().strip()
            subprocess.run(["git", "-C", str(root), "update-index", "--add", "--cacheinfo",
                            f"100644,{blob},data/caf\xe9".encode("latin-1")], check=True)
            tracked = blast_radius.tracked_files(root)
        self.assertIn("scripts/a.py", tracked)
        self.assertEqual(len(tracked), 2)
        self.assertIn("data/caf\ufffd", tracked)  # replaced, so printable: no lone surrogate

    def test_a_token_without_a_slash_is_a_basename_even_when_a_root_file_has_the_name(self):
        root, directory = make_repo({"README.md": "", "docs/README.md": "", "scripts/tool.py": ""})
        self.addCleanup(directory.cleanup)
        tracked = blast_radius.tracked_files(root)
        self.assertEqual(blast_radius.extract_citations("update README.md", tracked), [])
        self.assertEqual(blast_radius.extract_citations("update docs/README.md", tracked),
                         [Citation("docs/README.md")])
        self.assertEqual(blast_radius.extract_citations("`README.md`", ["README.md"]),
                         [Citation("README.md")])

    def test_a_leading_dot_slash_is_removed(self):
        self.assertEqual(self.cite("./scripts/tool.py:3"), [Citation("scripts/tool.py", 3, 3)])

    def test_dot_slash_names_a_file_from_the_repository_root(self):
        root, directory = make_repo({"README.md": "", "docs/README.md": "", "docs/guide.md": ""})
        self.addCleanup(directory.cleanup)
        tracked = blast_radius.tracked_files(root)
        self.assertEqual(blast_radius.extract_citations("see ./README.md", tracked),
                         [Citation("README.md")])
        self.assertEqual(blast_radius.extract_citations("see ./guide.md", tracked), [])
        self.assertEqual(blast_radius.extract_citations("see guide.md", tracked),
                         [Citation("docs/guide.md")])  # a bare name is unique, so it counts

    def test_huge_line_numbers_do_not_crash(self):
        self.assertEqual(self.cite("scripts/tool.py:" + "9" * 5000), [Citation("scripts/tool.py")])
        self.assertEqual(self.cite("scripts/tool.py:1-" + "9" * 5000),
                         [Citation("scripts/tool.py")])

    def test_untracked_path_typo_and_url_are_ignored(self):
        self.assertEqual(self.cite("scripts/other.py scripts/tol.py"), [])
        self.assertEqual(self.cite("https://example.com/scripts/tool.py"), [])

    def test_any_extension_or_none_counts(self):
        paths = [citation.path for citation in self.cite("`config/settings.json` and LICENSE, Makefile")]
        self.assertEqual(sorted(paths), ["LICENSE", "Makefile", "config/settings.json"])

    def test_the_same_citation_is_listed_once(self):
        self.assertEqual(len(self.cite("scripts/tool.py:3 and again scripts/tool.py:3")), 1)

    def test_plan_with_a_blast_radius_section_reads_only_its_files_line(self):
        plan = (
            "## Technical Context\n\nUses `scripts/tool.py:1-5`.\n\n"
            "## Blast radius\n\n- Route: code\n"
            "- Files: `config/settings.json`,\n  `LICENSE`\n- Overlaps: none `Makefile`\n\n"
            "## Complexity Tracking\n\n`docs/README.md`\n"
        )
        paths = [c.path for c in blast_radius.plan_citations(plan, self.tracked)]
        self.assertEqual(sorted(paths), ["LICENSE", "config/settings.json"])

    def test_plan_without_a_blast_radius_section_is_read_whole(self):
        plan = "## Technical Context\n\nUses `scripts/tool.py:1-5` and LICENSE.\n"
        paths = [c.path for c in blast_radius.plan_citations(plan, self.tracked)]
        self.assertEqual(sorted(paths), ["LICENSE", "scripts/tool.py"])

    def files_line(self, text):
        return blast_radius.blast_radius_files_line(text)

    def section(self, files, route="code"):
        return (f"## Blast radius\n\n- Files: {files}\n- Route: {route}\n\n"
                f"<!-- blast-radius: route={route} profile=default compared=0 -->\n")

    def test_the_files_line_comes_from_the_last_section_not_the_first(self):
        plan = "# Plan\n\n" + self.section("`old.py`") + "\ntext\n\n" + self.section("`new.py`")
        self.assertEqual(self.files_line(plan), "- Files: `new.py`")

    def test_a_fenced_section_is_not_the_last_section(self):
        plan = self.section("`real.py`") + "\n```\n" + self.section("`example.py`") + "```\n"
        self.assertEqual(self.files_line(plan), "- Files: `real.py`")

    def test_a_section_bounded_by_provenance_ignores_a_later_heading_without_one(self):
        plan = self.section("`real.py`") + "\n## Blast radius\n\n- Files: `draft.py`\n"
        self.assertEqual(self.files_line(plan), "- Files: `real.py`")

    def test_with_no_provenance_line_the_last_heading_outside_fences_is_read(self):
        plan = ("## Blast radius\n\n- Files: `a.py`\n\n```\n## Blast radius\n\n- Files: `fenced.py`\n"
                "```\n\n## Blast radius\n\n- Files: `b.py`\n")
        self.assertEqual(self.files_line(plan), "- Files: `b.py`")

    def test_a_crlf_section_is_read(self):
        plan = self.section("`a.py`").replace("\n", "\r\n")
        self.assertEqual(self.files_line(plan), "- Files: `a.py`")

    def test_the_last_pair_is_read_even_when_it_is_not_well_formed(self):
        plan = (self.section("`old.py`") + "\n## Blast radius\n\n- Files: `mine.py`\n\nauthor text\n\n"
                "<!-- blast-radius: route=code profile=default compared=0 -->\n")
        self.assertEqual(self.files_line(plan), "- Files: `mine.py`")

    def test_a_section_stops_at_a_heading_with_up_to_three_leading_spaces(self):
        plan = "## Blast radius\n\n- Route: code\n   ## Other\n- Files: `late.py`\n"
        self.assertEqual(self.files_line(plan), "")

    def test_a_fence_opened_after_a_lone_carriage_return_hides_a_heading_from_the_reader(self):
        plan = "## Blast radius\n\n- Files: `real.py`\n\nx\r```\n## Blast radius\n\n- Files: `fenced.py`\n"
        self.assertEqual(self.files_line(plan), "- Files: `real.py`")

    def test_no_heading_gives_none_and_a_section_without_files_gives_empty(self):
        self.assertIsNone(self.files_line("text\n"))
        self.assertEqual(self.files_line("## Blast radius\n\n- Route: code\n"), "")


def item(item_id, *citations, kind="typed-issue"):
    return blast_radius.WorkItem(item_id, kind, list(citations), "test")


def lines(path, start, end=None):
    return Citation(path, start, start if end is None else end)


WHOLE = "scripts/a.py"


class ClassificationTest(unittest.TestCase):
    def overlap(self, a, b):
        return blast_radius.find_overlaps([item("#1", *a), item("#2", *b)])

    def only(self, a, b):
        [overlap] = self.overlap(a, b)
        return overlap

    def test_thresholds_are_module_constants(self):
        self.assertEqual(blast_radius.SAME_AREA_GAP, 60)
        self.assertEqual(blast_radius.WHOLE_FILE_RANGE, 40)

    def test_intersecting_ranges_are_same_lines(self):
        self.assertEqual(self.only([lines(WHOLE, 10, 20)], [lines(WHOLE, 20, 30)]).cls, "same-lines")
        self.assertEqual(self.only([lines(WHOLE, 5)], [lines(WHOLE, 5)]).cls, "same-lines")

    def test_a_gap_of_at_most_60_lines_is_same_area(self):
        # Lines 11..70 lie between line 10 and line 71: a gap of 60.
        self.assertEqual(self.only([lines(WHOLE, 10)], [lines(WHOLE, 71)]).cls, "same-area")
        self.assertEqual(self.only([lines(WHOLE, 71)], [lines(WHOLE, 10)]).cls, "same-area")
        self.assertEqual(self.only([lines(WHOLE, 10)], [lines(WHOLE, 72)]).cls, "same-file")

    def test_a_whole_file_citation_gives_same_file(self):
        self.assertEqual(self.only([Citation(WHOLE)], [lines(WHOLE, 5)]).cls, "same-file")
        self.assertEqual(self.only([Citation(WHOLE)], [Citation(WHOLE)]).cls, "same-file")

    def test_different_files_do_not_overlap(self):
        self.assertEqual(self.overlap([Citation("a.py")], [Citation("b.py")]), [])

    def test_a_pair_is_reported_once_with_its_tightest_class_and_evidence(self):
        a = [Citation("x.py"), lines("y.py", 10, 20), lines("z.py", 1, 2)]
        b = [Citation("x.py"), lines("y.py", 15, 25), lines("z.py", 90, 95)]
        [overlap] = self.overlap(a, b)
        self.assertEqual(overlap.items, ("#1", "#2"))
        self.assertEqual(overlap.cls, "same-lines")
        self.assertEqual(overlap.path, "y.py")
        self.assertEqual(overlap.evidence, (lines("y.py", 10, 20), lines("y.py", 15, 25)))

    def test_the_first_of_two_equally_tight_pairs_is_the_evidence(self):
        a = [lines("y.py", 10, 20), lines("y.py", 12, 14)]
        b = [lines("y.py", 11, 13), lines("y.py", 15, 16)]
        [overlap] = self.overlap(a, b)
        self.assertEqual(overlap.evidence, (lines("y.py", 10, 20), lines("y.py", 11, 13)))

    def test_many_citations_on_mostly_different_paths_are_compared_quickly(self):
        first = [Citation(f"first/{n}.py", 1, 2) for n in range(50_000)] + [lines("y.py", 1, 5)]
        second = [Citation(f"second/{n}.py", 1, 2) for n in range(5_000)] + [lines("y.py", 3, 8)]
        started = time.monotonic()
        overlap = blast_radius.tightest_overlap(item("#1", *first), item("#2", *second))
        self.assertLess(time.monotonic() - started, 1.0)
        self.assertEqual((overlap.cls, overlap.path), ("same-lines", "y.py"))

    def test_lines_name_items_in_id_order_with_their_own_ranges(self):
        [overlap] = blast_radius.find_overlaps([
            item("specs/011-x", lines("a.py", 420, 431)), item("#90", lines("a.py", 380, 388))])
        self.assertEqual(
            blast_radius.overlap_line(overlap),
            "#90 and specs/011-x change nearby lines in `./a.py` (380-388 and 420-431): "
            "do one after the other")
        [overlap] = blast_radius.find_overlaps([
            item("#71", lines("a.py", 385, 390)), item("#63", lines("a.py", 380, 388))])
        self.assertEqual(
            blast_radius.overlap_line(overlap),
            "#63 and #71 change the same lines in `./a.py` (380-388 and 385-390): "
            "don't work on both at once")
        [overlap] = blast_radius.find_overlaps([item("#9", Citation("a.py")), item("#10", Citation("a.py"))])
        self.assertEqual(
            blast_radius.overlap_line(overlap),
            "#9 and #10 change the same file `./a.py`: fine in parallel, expect merge conflicts")

    def test_the_single_item_form_names_only_the_other_item(self):
        [overlap] = blast_radius.find_overlaps([
            item("#63", lines("a.py", 380, 388)), item("#71", lines("a.py", 420, 431))])
        self.assertEqual(
            blast_radius.overlap_line(overlap, me="#63"),
            "#71 changes nearby lines in `./a.py` (420-431): do one after the other")
        self.assertEqual(
            blast_radius.overlap_line(overlap, me="#71"),
            "#63 changes nearby lines in `./a.py` (380-388): do one after the other")
        [overlap] = blast_radius.find_overlaps([item("#1", lines("a.py", 5)), item("#2", lines("a.py", 5))])
        self.assertEqual(blast_radius.overlap_line(overlap, me="#1"),
                         "#2 changes the same lines in `./a.py` (5): don't work on both at once")
        [overlap] = blast_radius.find_overlaps([item("#1", Citation("a.py")), item("#2", Citation("a.py"))])
        self.assertEqual(blast_radius.overlap_line(overlap, me="#2"),
                         "#1 changes the same file `./a.py`: fine in parallel, expect merge conflicts")

    def test_the_closest_pair_of_citations_in_a_file_decides(self):
        a = [lines(WHOLE, 10), lines(WHOLE, 500)]
        b = [lines(WHOLE, 505)]
        overlap = self.only(a, b)
        self.assertEqual(overlap.cls, "same-area")
        self.assertEqual(overlap.evidence, (lines(WHOLE, 500), lines(WHOLE, 505)))

    def test_an_item_is_never_paired_with_itself(self):
        one = item("#1", Citation("a.py"))
        self.assertEqual(blast_radius.find_overlaps([one, one]), [])
        self.assertEqual(blast_radius.find_overlaps([one]), [])

    def test_every_pair_of_three_items_is_considered(self):
        items = [item(f"#{n}", Citation("a.py")) for n in (1, 2, 3)]
        pairs = [overlap.items for overlap in blast_radius.find_overlaps(items)]
        self.assertEqual(pairs, [("#1", "#2"), ("#1", "#3"), ("#2", "#3")])


FEATURE = "specs/900-example"


def phase_body(feature=FEATURE, key="phase-1"):
    return f"Phase\n\n{roadmap_issues.phase_marker(feature, key)}\n"


class ReadItemsTest(unittest.TestCase):
    def setUp(self):
        self.root, directory = make_repo({
            "scripts/a.py": "", "scripts/b.py": "", "scripts/c.py": "", "docs/d.md": "",
            f"{FEATURE}/plan.md": "main plan: `docs/d.md`\n",
        })
        self.addCleanup(directory.cleanup)
        git(self.root, "commit", "-q", "-m", "init")
        git(self.root, "update-ref", "refs/remotes/origin/main", "HEAD")
        self.fake = FakeGitHub()
        patcher = patch.object(blast_radius, "gh", self.fake)
        patcher.start()
        self.addCleanup(patcher.stop)

    def read(self):
        items, counts = blast_radius.read_items(API, self.root)
        return {item.id: item for item in items}, counts

    def test_typed_issues_are_read_whole_and_spec_issues_are_not(self):
        for number, title in enumerate(("CHORE:", "CI:", "DOCS:", "FIX:", "REFACTOR:", "TEST:", "SPEC:"), 1):
            self.fake.add_issue(number, f"touches `scripts/a.py:{number}`", title=f"{title} thing")
        self.fake.add_issue(8, "not typed `scripts/a.py`", title="Question")
        items, counts = self.read()
        self.assertEqual(sorted(items), ["#1", "#2", "#3", "#4", "#5", "#6"])
        self.assertEqual(items["#4"].kind, "typed-issue")
        self.assertEqual(items["#4"].citations, [Citation("scripts/a.py", 4, 4)])
        self.assertEqual((counts.typed_issues, counts.features), (6, 0))

    def test_pull_requests_and_closed_issues_are_dropped(self):
        self.fake.add_pull_request(1, "FIX: from a pull request", body="`scripts/a.py`")
        self.fake.add_issue(2, "`scripts/a.py`", title="FIX: closed", state="closed")
        items, counts = self.read()
        self.assertEqual(items, {})
        self.assertEqual(counts.compared, 0)

    def test_a_listing_longer_than_one_page_is_read_in_full(self):
        self.fake.page_size = 2
        for number in range(1, 6):
            self.fake.add_issue(number, "`scripts/a.py`", title="FIX: thing")
        items, _ = self.read()
        self.assertEqual(len(items), 5)

    def test_a_feature_comes_from_its_open_phase_issues_and_is_one_item(self):
        self.fake.add_issue(10, phase_body(key="phase-1"), title="Phase 1: x")
        self.fake.add_issue(11, phase_body(key="phase-2"), title="Phase 2: y")
        self.fake.add_issue(12, phase_body(key="phase-3"), title="Phase 3: z", state="closed")
        self.fake.add_issue(13, phase_body(feature="specs/901-other"), title="Phase 1: o")
        items, counts = self.read()
        self.assertEqual(sorted(items), [FEATURE, "specs/901-other"])
        self.assertEqual(items[FEATURE].kind, "feature")
        self.assertEqual((counts.typed_issues, counts.features), (0, 2))

    def test_files_are_united_from_every_linked_branch_and_origin_main(self):
        self.fake.add_issue(10, phase_body(key="phase-1"), title="Phase 1: x")
        self.fake.add_issue(11, phase_body(key="phase-2"), title="Phase 2: y")
        self.fake.linked_branches[10] = ["10-phase-1"]
        self.fake.linked_branches[11] = ["11-phase-2", "11-phase-2-retry"]
        self.fake.files[("10-phase-1", f"{FEATURE}/tasks.md")] = "- [ ] T001 `scripts/a.py:5-9`\n"
        self.fake.files[("11-phase-2", f"{FEATURE}/plan.md")] = (
            "## Blast radius\n\n- Files: `scripts/b.py`\n\n## Other\n`scripts/c.py`\n")
        self.fake.files[("11-phase-2-retry", f"{FEATURE}/tasks.md")] = "`scripts/a.py:5-9` again\n"
        items, _ = self.read()
        self.assertEqual(items[FEATURE].citations, [
            Citation("scripts/a.py", 5, 9), Citation("scripts/b.py"), Citation("docs/d.md"),
        ])

    def test_a_branch_name_with_a_slash_is_read(self):
        self.fake.add_issue(10, phase_body(), title="Phase 1: x")
        self.fake.linked_branches[10] = ["feature/10-phase-1"]
        self.fake.files[("feature/10-phase-1", f"{FEATURE}/tasks.md")] = "`scripts/c.py`\n"
        items, _ = self.read()
        self.assertIn(Citation("scripts/c.py"), items[FEATURE].citations)

    def test_a_feature_with_no_files_anywhere_has_no_citations(self):
        self.fake.add_issue(10, phase_body(feature="specs/901-other"), title="Phase 1: o")
        self.fake.add_issue(11, "no files here", title="FIX: thing")
        self.fake.add_issue(12, "`scripts/a.py`", title="FIX: other")
        items, counts = self.read()
        self.assertEqual(items["specs/901-other"].citations, [])
        self.assertEqual((counts.compared, counts.without_citations), (3, 2))

    def test_untrusted_authors_are_skipped_and_counted(self):
        self.fake.add_issue(1, "`scripts/a.py`", title="FIX: outsider",
                            author="stranger", author_association="NONE")
        self.fake.add_issue(2, phase_body(), title="Phase 1: planted",
                            author="stranger", author_association="NONE")
        self.fake.add_issue(3, "`scripts/a.py`", title="Question",
                            author="stranger", author_association="NONE")
        self.fake.add_issue(4, "`scripts/a.py`", title="FIX: bot",
                            author="helper[bot]", author_association="NONE")
        items, counts = self.read()
        self.assertEqual(list(items), ["#4"])
        self.assertEqual(counts.skipped_untrusted, 2)
        self.assertEqual(counts.compared, 1)

    def test_nothing_compared_when_no_item_cites_a_file(self):
        self.fake.add_issue(1, "no files", title="FIX: thing")
        _, counts = self.read()
        self.assertTrue(counts.nothing_compared)
        self.fake.add_issue(2, "`scripts/a.py`", title="FIX: other")
        _, counts = self.read()
        self.assertFalse(counts.nothing_compared)

    def test_a_failing_read_raises_instead_of_returning_nothing(self):
        self.fake.unauthenticated = True
        with self.assertRaises(blast_radius.ReadError) as raised:
            blast_radius.read_items(API, self.root)
        self.assertIn("issues", str(raised.exception))

    def test_a_failing_branch_read_raises(self):
        self.fake.add_issue(10, phase_body(), title="Phase 1: x")
        self.fake.linked_branches[10] = ["10-phase-1"]
        self.fake.fail_on = lambda args: any("/contents/" in arg for arg in args)
        with self.assertRaises(blast_radius.ReadError):
            blast_radius.read_items(API, self.root)

    def test_a_contents_answer_that_is_not_a_base64_file_is_a_read_error(self):
        self.fake.add_issue(10, phase_body(), title="Phase 1: x")
        self.fake.linked_branches[10] = ["10-phase-1"]
        path = f"{FEATURE}/tasks.md"
        for payload in (
            {"type": "file", "encoding": "none", "content": ""},  # a file that is too large
            [{"type": "file", "name": "tasks.md"}],  # a directory
            {"type": "symlink", "target": "x"},
            {"type": "file", "encoding": "base64"},
            "text",
        ):
            with self.subTest(payload=payload):
                self.fake.contents_payloads[("10-phase-1", path)] = payload
                with self.assertRaises(blast_radius.ReadError):
                    blast_radius.read_items(API, self.root)

    def test_only_a_real_404_means_no_file(self):
        self.fake.add_issue(10, phase_body(), title="Phase 1: x")
        self.fake.linked_branches[10] = ["10-phase-1"]
        real = self.fake.__call__

        def fail(*args, check=True):
            if any("/contents/" in arg for arg in args):
                return SimpleNamespace(returncode=1, stdout="", stderr="gh: error 4040 (HTTP 502)")
            return real(*args, check=check)

        with patch.object(blast_radius, "gh", fail):
            with self.assertRaises(blast_radius.ReadError):
                blast_radius.read_items(API, self.root)

    def test_a_feature_path_that_is_not_a_plain_spec_folder_is_ignored(self):
        self.fake.add_issue(10, phase_body(feature="specs/../etc"), title="Phase 1: x")
        self.fake.add_issue(11, phase_body(feature="other/x"), title="Phase 1: y")
        self.fake.add_issue(12, phase_body(feature="specs/a$b"), title="Phase 1: z")
        items, counts = self.read()
        self.assertEqual(items, {})
        self.assertEqual(counts.skipped_untrusted, 0)
        self.assertEqual((counts.features, counts.compared), (0, 0))

    def test_feature_paths_are_quoted_in_contents_requests(self):
        self.fake.add_issue(10, phase_body(feature="specs/900-a.b_c"), title="Phase 1: x")
        self.fake.linked_branches[10] = ["10-phase-1"]
        self.read()
        calls = [call for call in self.fake.calls if any("/contents/" in a for a in call)]
        self.assertTrue(calls)
        self.assertTrue(all("specs/900-a.b_c/" in " ".join(call) for call in calls))

    def test_a_linked_branch_without_a_ref_is_skipped(self):
        self.fake.add_issue(10, phase_body(), title="Phase 1: x")
        self.fake.linked_branches[10] = [None, "10-phase-1"]
        self.fake.files[("10-phase-1", f"{FEATURE}/tasks.md")] = "`scripts/a.py`\n"
        items, _ = self.read()
        # The second citation comes from the plan on origin/main.
        self.assertEqual(items[FEATURE].citations, [Citation("scripts/a.py"), Citation("docs/d.md")])

    def test_git_ls_files_runs_once_per_read(self):
        self.fake.add_issue(1, "`scripts/a.py`", title="FIX: x")
        real_run = blast_radius.run
        with patch.object(blast_radius, "run", side_effect=real_run) as spy:
            blast_radius.read_items(API, self.root)
        listings = [c for c in spy.call_args_list if "ls-files" in c.args]
        self.assertEqual(len(listings), 1)

    def test_a_missing_origin_main_is_a_read_error_not_a_feature_naming_no_files(self):
        git(self.root, "update-ref", "-d", "refs/remotes/origin/main")
        self.fake.add_issue(10, phase_body(), title="Phase 1: x")
        with self.assertRaises(blast_radius.ReadError) as raised:
            blast_radius.read_items(API, self.root)
        self.assertEqual(str(raised.exception), "could not read origin/main: run git fetch origin")

    def test_the_command_exits_2_with_the_message_and_never_says_no_overlap(self):
        git(self.root, "update-ref", "-d", "refs/remotes/origin/main")
        self.fake.add_issue(10, phase_body(), title="Phase 1: x")
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = blast_radius.main(["collisions"], root=self.root)
        self.assertEqual((code, out.getvalue()), (2, ""))
        self.assertEqual(err.getvalue(), "Error: could not read origin/main: run git fetch origin\n")

    def test_recheck_names_the_missing_ref_with_its_own_prefix(self):
        git(self.root, "update-ref", "-d", "refs/remotes/origin/main")
        self.fake.add_issue(10, phase_body(), title="Phase 1: x")
        self.fake.add_issue(1, "`scripts/a.py`", title="FIX: x")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = blast_radius.main(["recheck", "--issue", "1"], root=self.root)
        self.assertEqual(code, 2)
        self.assertEqual(out.getvalue(),
                         "Blast radius recheck could not run: could not read origin/main: "
                         "run git fetch origin\n")

    def test_a_missing_file_on_an_existing_origin_main_stays_absent(self):
        self.fake.add_issue(10, phase_body(feature="specs/901-other"), title="Phase 1: o")
        items, _ = blast_radius.read_items(API, self.root)
        self.assertEqual(items[0].citations, [])

    def test_a_feature_has_its_phase_issue_numbers_and_other_items_have_none(self):
        self.fake.add_issue(10, phase_body(key="phase-1"), title="Phase 1: x")
        self.fake.add_issue(11, phase_body(key="phase-2"), title="Phase 2: y")
        self.fake.add_issue(12, "`scripts/a.py`", title="FIX: z")
        items, _ = self.read()
        self.assertEqual(items[FEATURE].issues, (10, 11))
        self.assertEqual(items["#12"].issues, ())

    def test_a_work_item_made_without_issues_has_none(self):
        self.assertEqual(blast_radius.WorkItem("#1", "typed-issue", [], "").issues, ())

    def test_a_page_cap_stops_at_that_many_pages_and_names_the_cap(self):
        for number in range(1, 252):
            self.fake.add_issue(number, "`scripts/a.py`", title="FIX: thing")
        with self.assertRaises(blast_radius.ReadError) as raised:
            blast_radius.read_items(API, self.root, max_pages=2)
        self.assertIn("more than 2 pages", str(raised.exception))
        pages = [call for call in self.fake.calls if any("issues?state=open" in a for a in call)]
        self.assertEqual(len(pages), 3)  # two pages, then one more to see that there is another

    def test_a_listing_that_fits_the_cap_is_read_in_full(self):
        for number in range(1, 201):
            self.fake.add_issue(number, "`scripts/a.py`", title="FIX: thing")
        items, _ = blast_radius.read_items(API, self.root, max_pages=2)
        self.assertEqual(len(items), 200)

    def test_pull_requests_do_not_count_as_issues_under_a_cap(self):
        self.fake.add_pull_request(1, "FIX: from a pull request", body="`scripts/a.py`")
        self.fake.add_issue(2, "`scripts/a.py`", title="FIX: x", author="outsider",
                            author_association="NONE")
        self.fake.add_issue(3, "`scripts/b.py`", title="FIX: y")
        items, counts = blast_radius.read_items(API, self.root, max_pages=2)
        self.assertEqual([item.id for item in items], ["#3"])
        self.assertEqual(counts.skipped_untrusted, 1)

    def test_an_issue_number_that_is_not_a_count_is_a_read_error(self):
        for number in (True, "5", -1, 1.5, None):
            issue = {"number": number, "title": "FIX: x", "body": "`scripts/a.py`",
                     "author": "a", "author_association": "OWNER", "labels": []}
            with self.subTest(number=number), \
                    patch.object(blast_radius, "list_open_issues", return_value=[issue]):
                with self.assertRaises(blast_radius.ReadError):
                    blast_radius.read_items(API, self.root)

    def test_the_default_stays_unlimited_for_the_other_commands(self):
        self.fake.page_size = 1
        for number in range(1, 15):
            self.fake.add_issue(number, "`scripts/a.py`", title="FIX: thing")
        items, _ = blast_radius.read_items(API, self.root)
        self.assertEqual(len(items), 14)


CONTEXT = """\
[project]
name = "Example"
description = "An example project"

[github_project]
owner = "example-org"
number = 123

[review]
required_approvals = 1
"""
AGENTS = "[profiles.default.claude]\nmodel = \"m\"\n"
COUNTS = ("Compared {} issues and {} features in progress "
          "({} name no files; skipped {} from outside contributors).")


class CollisionsTest(unittest.TestCase):
    def setUp(self):
        self.root, directory = make_repo({
            "scripts/a.py": "", "scripts/b.py": "", "docs/d.md": "",
            "project-context.toml": CONTEXT,
            "agent-definitions/agents.toml": AGENTS,
        })
        self.addCleanup(directory.cleanup)
        set_origin_main(self.root)
        self.fake = FakeGitHub()
        patcher = patch.object(blast_radius, "gh", self.fake)
        patcher.start()
        self.addCleanup(patcher.stop)

    def issue(self, number, body, title="FIX: thing"):
        self.fake.add_issue(number, body, title=title)

    def collisions(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = blast_radius.main(["collisions", *args], root=self.root)
        return code, out.getvalue(), err.getvalue()

    def test_same_lines(self):
        self.issue(1, "`scripts/a.py:10-20`")
        self.issue(2, "`scripts/a.py:15-25`")
        code, out, _ = self.collisions()
        self.assertEqual(code, 0)
        self.assertEqual(out.splitlines(), [
            "#1 and #2 change the same lines in `scripts/a.py` (10-20 and 15-25): don't work on both at once",
            COUNTS.format(2, 0, 0, 0),
        ])

    def test_same_area(self):
        self.issue(1, "`scripts/a.py:10-20`")
        self.issue(2, "`scripts/a.py:50`")
        _, out, _ = self.collisions()
        self.assertIn("#1 and #2 change nearby lines in `scripts/a.py` (10-20 and 50): do one after the other", out)

    def test_same_file(self):
        self.issue(1, "`scripts/a.py`")
        self.issue(2, "`scripts/a.py:5`")
        _, out, _ = self.collisions()
        self.assertIn("#1 and #2 change the same file `scripts/a.py`: fine in parallel, "
                      "expect merge conflicts", out)

    def test_lines_are_sorted_by_class_then_by_item_id(self):
        self.issue(9, "`docs/d.md`")
        self.issue(10, "`docs/d.md` `scripts/b.py:1`")
        self.issue(2, "`scripts/a.py:1`")
        self.issue(3, "`scripts/a.py:300`")
        self.issue(4, "`scripts/b.py:1`")
        self.issue(5, "`scripts/a.py:1`")
        _, out, _ = self.collisions()
        starts = [line.split(" change ")[0] for line in out.splitlines()[:-1]]
        self.assertEqual(starts, ["#2 and #5", "#4 and #10", "#2 and #3", "#3 and #5", "#9 and #10"])

    def test_item_limits_to_pairs_with_that_item(self):
        self.issue(1, "`scripts/a.py`")
        self.issue(2, "`scripts/a.py`")
        self.issue(3, "`scripts/a.py`")
        _, out, _ = self.collisions("--item", "#2")
        self.assertEqual(len(out.splitlines()), 3)
        self.assertNotIn("#1 and #3", out)

    def test_no_overlap_when_items_were_compared(self):
        self.issue(1, "`scripts/a.py`")
        self.issue(2, "`scripts/b.py`")
        code, out, _ = self.collisions()
        self.assertEqual(code, 0)
        self.assertEqual(out.splitlines(), ["No overlap.", COUNTS.format(2, 0, 0, 0)])

    def test_nothing_compared_is_not_no_overlap(self):
        self.issue(1, "no files")
        code, out, _ = self.collisions()
        self.assertEqual(code, 0)
        self.assertEqual(out.splitlines(), [
            "Nothing compared: no open issue or feature in progress names a file in this repository.",
            COUNTS.format(1, 0, 1, 0),
        ])
        self.assertNotIn("No overlap", out)

    def test_counts_name_features_and_skipped_issues(self):
        self.issue(1, "`scripts/a.py`")
        self.fake.add_issue(2, phase_body(), title="Phase 1: x")
        self.fake.add_issue(3, "`scripts/a.py`", title="FIX: x", author="s", author_association="NONE")
        _, out, _ = self.collisions()
        self.assertIn(COUNTS.format(1, 1, 1, 1), out)

    def test_draft_is_compared_with_open_items(self):
        self.issue(1, "`scripts/a.py:10-20`")
        self.issue(2, "`scripts/b.py`")
        draft = self.root / "draft.md"
        draft.write_text("will change `scripts/a.py:12`", encoding="utf-8")
        code, out, _ = self.collisions("--draft", str(draft), "--as", "77")
        self.assertEqual(code, 0)
        self.assertIn("#1 and #77 change the same lines in `scripts/a.py` (10-20 and 12)", out)
        self.assertEqual(len(out.splitlines()), 2)
        self.assertNotIn("#2", out)

    def test_leading_zeros_in_an_issue_number_are_dropped(self):
        self.issue(1, "`scripts/a.py:10-20`")
        draft = self.root / "draft.md"
        draft.write_text("`scripts/a.py:12`", encoding="utf-8")
        for value in ("0077", "#0077"):
            with self.subTest(value=value):
                code, out, _ = self.collisions("--draft", str(draft), "--as", value)
                self.assertEqual(code, 0)
                self.assertIn("#1 and #77 change the same lines", out)
        self.assertEqual(blast_radius.normalize_id("#007"), "#7")
        self.assertEqual(blast_radius.normalize_id("0"), "#0")
        with self.assertRaises(blast_radius.UsageError):
            blast_radius.normalize_id("9" * 5000)

    def test_draft_replaces_the_open_item_with_the_same_id(self):
        self.issue(123, "`scripts/a.py`")
        self.issue(1, "`scripts/a.py`")
        self.issue(2, "`scripts/b.py`")
        draft = self.root / "draft.md"
        draft.write_text("now `scripts/b.py`", encoding="utf-8")
        for name in ("123", "#123"):
            _, out, _ = self.collisions("--draft", str(draft), "--as", name)
            self.assertIn("#2 and #123 change the same file `scripts/b.py`", out)
            self.assertNotIn("#1 and", out)
            self.assertNotIn("and #1 ", out)

    def test_draft_can_name_a_feature(self):
        self.fake.add_issue(10, phase_body(), title="Phase 1: x")
        draft = self.root / "draft.md"
        draft.write_text("`scripts/a.py`", encoding="utf-8")
        self.issue(1, "`scripts/a.py`")
        _, out, _ = self.collisions("--draft", str(draft), "--as", FEATURE)
        self.assertIn(f"#1 and {FEATURE} change the same file", out)

    def test_a_draft_that_is_not_utf8_or_not_a_file_exits_1(self):
        bad = self.root / "bad.md"
        bad.write_bytes(b"\xff\xfe\x00bad")
        code, out, err = self.collisions("--draft", str(bad), "--as", "1")
        self.assertEqual(code, 1)
        self.assertEqual(err.splitlines(), [f"Error: cannot read draft file {bad}: not UTF-8 text"])
        self.assertEqual(out, "")
        folder = self.root / "folder.md"
        folder.mkdir()
        code, _, err = self.collisions("--draft", str(folder), "--as", "1")
        self.assertEqual(code, 1)
        self.assertEqual(len(err.splitlines()), 1)

    def test_a_draft_that_cannot_be_opened_gives_the_reason(self):
        draft = self.root / "draft.md"
        draft.write_text("x", encoding="utf-8")
        with patch.object(Path, "read_text", side_effect=PermissionError(13, "Permission denied")):
            code, _, err = self.collisions("--draft", str(draft), "--as", "1")
        self.assertEqual(code, 1)
        self.assertEqual(err.splitlines(), [f"Error: cannot read draft file {draft}: Permission denied"])

    def test_missing_draft_file_exits_1(self):
        code, out, err = self.collisions("--draft", str(self.root / "nope.md"), "--as", "1")
        self.assertEqual(code, 1)
        self.assertIn("nope.md", err)
        self.assertEqual(out, "")

    def test_draft_needs_as_and_as_needs_draft(self):
        self.assertEqual(self.collisions("--draft", "x.md")[0], 1)
        self.assertEqual(self.collisions("--as", "1")[0], 1)
        self.assertEqual(self.collisions("--item", "abc")[0], 1)

    def test_bad_blast_radius_section_exits_1(self):
        (self.root / "project-context.toml").write_text(
            CONTEXT + "\n[blast_radius.routes]\nDocs = \"default\"\n", encoding="utf-8")
        code, out, err = self.collisions()
        self.assertEqual(code, 1)
        self.assertIn("blast_radius.routes", err)
        self.assertEqual(out, "")

    def test_route_with_an_unknown_profile_exits_1(self):
        (self.root / "project-context.toml").write_text(
            CONTEXT + "\n[blast_radius.routes]\ncode = \"missing\"\n", encoding="utf-8")
        code, _, err = self.collisions()
        self.assertEqual(code, 1)
        self.assertIn('profile "missing" is not defined in agent-definitions/agents.toml', err)

    def test_a_valid_route_table_is_accepted(self):
        (self.root / "project-context.toml").write_text(
            CONTEXT + "\n[blast_radius.routes]\ncode = \"default\"\n", encoding="utf-8")
        self.issue(1, "`scripts/a.py`")
        self.assertEqual(self.collisions()[0], 0)

    def test_unreadable_items_exit_2_and_never_say_no_overlap(self):
        self.issue(1, "`scripts/a.py`")
        for switch in ("unauthenticated", "fail_on"):
            if switch == "unauthenticated":
                self.fake.unauthenticated = True
            else:
                self.fake.unauthenticated = False
                self.fake.fail_on = lambda args: "issues?state=open" in " ".join(args)
            code, out, err = self.collisions()
            self.assertEqual(code, 2)
            self.assertIn("could not read", err)
            self.assertNotIn("No overlap", out + err)
            self.assertEqual(out, "")

    def write_draft(self, text):
        draft = self.root / "draft.md"
        draft.write_text(text, encoding="utf-8")
        return str(draft)

    def test_a_draft_that_names_no_file_is_not_no_overlap(self):
        self.issue(1, "`scripts/a.py`")
        self.issue(2, "`scripts/a.py`")
        code, out, _ = self.collisions("--draft", self.write_draft("edit scripts/typo.py"), "--as", "77")
        self.assertEqual(code, 0)
        self.assertEqual(out.splitlines(), [
            "Nothing compared: #77 names no file in this repository.", COUNTS.format(2, 0, 0, 0)])

    def test_an_item_that_names_no_file_is_not_no_overlap(self):
        self.issue(1, "no files here")
        self.issue(2, "`scripts/a.py`")
        code, out, _ = self.collisions("--item", "1")
        self.assertEqual(code, 0)
        self.assertEqual(out.splitlines()[0], "Nothing compared: #1 names no file in this repository.")
        self.assertNotIn("No overlap", out)

    def test_the_item_without_a_draft_is_left_out_of_the_counts_and_the_nothing_compared_test(self):
        self.issue(1, "`scripts/a.py`")
        code, out, _ = self.collisions("--item", "1")
        self.assertEqual(code, 0)
        self.assertEqual(out.splitlines(), [blast_radius.NOTHING_COMPARED, COUNTS.format(0, 0, 0, 0)])

    def test_the_item_without_a_draft_is_left_out_of_the_counts_of_the_others(self):
        self.issue(1, "`scripts/a.py`")
        self.issue(2, "`docs/d.md`")
        self.issue(3, "no files")
        code, out, _ = self.collisions("--item", "1")
        self.assertEqual(code, 0)
        self.assertEqual(out.splitlines(), ["No overlap.", COUNTS.format(2, 0, 1, 0)])

    def test_an_item_that_is_not_open_is_said_so(self):
        self.issue(1, "`scripts/a.py`")
        self.issue(2, "`scripts/a.py`")
        for name, shown in (("#99", "#99"), ("99", "#99"), ("specs/999-none", "specs/999-none")):
            code, out, _ = self.collisions("--item", name)
            self.assertEqual(code, 0)
            self.assertEqual(out.splitlines()[0], f"{shown} is not an open issue or feature in progress.")
            self.assertNotIn("No overlap", out)

    def test_an_open_feature_can_be_the_item(self):
        self.fake.add_issue(10, phase_body(), title="Phase 1: x")
        self.issue(1, "`scripts/a.py`")
        _, out, _ = self.collisions("--item", FEATURE)
        self.assertEqual(out.splitlines()[0], f"Nothing compared: {FEATURE} names no file in this repository.")

    def test_a_draft_and_the_item_it_replaces_are_left_out_of_the_counts(self):
        self.issue(123, "no files")
        self.issue(1, "`scripts/a.py`")
        self.issue(2, "`scripts/a.py`")
        _, out, _ = self.collisions("--draft", self.write_draft("`scripts/a.py`"), "--as", "123")
        self.assertEqual(out.splitlines()[-1], COUNTS.format(2, 0, 0, 0))
        _, out, _ = self.collisions("--draft", self.write_draft("`scripts/a.py`"), "--as", "55")
        self.assertEqual(out.splitlines()[-1], COUNTS.format(3, 0, 1, 0))

    def test_git_ls_files_runs_once_with_a_draft(self):
        self.issue(1, "`scripts/a.py`")
        with patch.object(blast_radius, "run", side_effect=blast_radius.run) as spy:
            self.collisions("--draft", self.write_draft("`scripts/a.py`"), "--as", "55")
        self.assertEqual(sum("ls-files" in c.args for c in spy.call_args_list), 1)

    def test_no_command_and_half_a_draft_give_plain_usage_messages(self):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = blast_radius.main([], root=self.root)
        self.assertEqual(code, 1)
        self.assertTrue(err.getvalue().startswith("Error: name a command, for example: collisions"))
        self.assertIn("usage:", err.getvalue())
        _, _, err = self.collisions("--draft", "x.md")
        self.assertIn("Error: --draft and --as must be used together", err)

    def test_an_unexpected_problem_exits_2_with_one_line(self):
        with patch.object(blast_radius, "read_items", side_effect=RuntimeError("boom")):
            code, out, err = self.collisions()
        self.assertEqual(code, 2)
        self.assertEqual(err.splitlines(), ["Error: something went wrong: boom"])
        self.assertEqual(out, "")

    def test_a_missing_project_context_file_is_fine(self):
        (self.root / "project-context.toml").unlink()
        self.issue(1, "`scripts/a.py`")
        self.assertEqual(self.collisions()[0], 0)

    def route_context(self):
        (self.root / "project-context.toml").write_text(
            CONTEXT + "\n[blast_radius.routes]\ncode = \"default\"\n", encoding="utf-8")

    def test_a_missing_agents_toml_is_named(self):
        self.route_context()
        (self.root / "agent-definitions" / "agents.toml").unlink()
        code, out, err = self.collisions()
        self.assertEqual(code, 1)
        self.assertEqual(err.strip(), "Error: agent-definitions/agents.toml not found: "
                                      "it is needed to check the [blast_radius] routes.")
        self.assertEqual(out, "")

    def test_a_broken_agents_toml_is_named_and_not_blamed_on_the_context(self):
        self.route_context()
        (self.root / "agent-definitions" / "agents.toml").write_text("not = [valid", encoding="utf-8")
        code, _, err = self.collisions()
        self.assertEqual(code, 1)
        self.assertIn("agent-definitions/agents.toml is not valid", err)
        self.assertNotIn("project-context.toml", err)

    def test_an_unreadable_context_gives_one_line(self):
        (self.root / "project-context.toml").unlink()
        (self.root / "project-context.toml").mkdir()  # a folder, not a file
        code, _, err = self.collisions()
        self.assertEqual(code, 1)
        self.assertEqual(len(err.splitlines()), 1)

    def test_a_broken_context_names_the_context(self):
        (self.root / "project-context.toml").write_text("not = [valid", encoding="utf-8")
        code, _, err = self.collisions()
        self.assertEqual(code, 1)
        self.assertIn("project-context.toml", err)

    def test_fifty_open_items_are_fast(self):
        for number in range(1, 51):
            self.issue(number, f"`scripts/a.py:{number * 100}` `docs/d.md`")
        started = time.monotonic()
        code, out, _ = self.collisions()
        self.assertEqual(code, 0)
        self.assertLess(time.monotonic() - started, 30)
        self.assertEqual(len(out.splitlines()), 50 * 49 // 2 + 1)


LEAK = blast_radius.Failure("leak-to-template", "a published file names this repository",
                            ["scripts/export_toolkit.py", "templates/**"])
LOSS = blast_radius.Failure("data-loss", "a migration deletes records", ["migrations/**"])
ROUTES = {"docs": "default", "code": "implementation"}


def config(routes=ROUTES, failures=(LEAK, LOSS)):
    return blast_radius.BlastConfig(dict(routes), list(failures))


def build(files, items=(), skipped=0, cfg=None, **options):
    cfg = config() if cfg is None else cfg
    options.setdefault("route", "code")
    return blast_radius.build_report("#5", [Citation(f) for f in files], list(items), skipped, cfg,
                                     **options)


class BuildReportTest(unittest.TestCase):
    def test_a_cited_file_that_matches_a_failures_paths_puts_it_in_reach(self):
        report = build(["templates/deep/x.md", "docs/d.md"])
        self.assertEqual([f.name for f in report.in_reach], ["leak-to-template"])

    def test_a_path_match_is_exact_with_the_export_glob_rules(self):
        self.assertEqual(build(["migrations/x.sql"]).in_reach, [LOSS])
        self.assertEqual(build(["migrationsx/x.sql"]).in_reach, [])

    def test_a_failure_is_listed_once_even_if_several_files_match(self):
        report = build(["templates/a.md", "templates/b.md", "scripts/export_toolkit.py"])
        self.assertEqual(report.in_reach, [LEAK])

    def test_in_reach_adds_a_failure_by_name(self):
        report = build(["docs/d.md"], in_reach=["data-loss"])
        self.assertEqual(report.in_reach, [LOSS])

    def test_in_reach_cannot_remove_a_path_match_and_does_not_duplicate_it(self):
        report = build(["migrations/x.sql"], in_reach=["data-loss", "leak-to-template"])
        self.assertEqual(report.in_reach, [LEAK, LOSS])  # configuration order

    def test_an_unknown_in_reach_name_is_a_usage_error_naming_it(self):
        with self.assertRaisesRegex(blast_radius.UsageError, "no-such-failure"):
            build(["docs/d.md"], in_reach=["no-such-failure"])

    def test_in_reach_with_no_list_set_is_a_usage_error_naming_it(self):
        with self.assertRaisesRegex(blast_radius.UsageError, "data-loss"):
            build(["docs/d.md"], cfg=config(failures=()), in_reach=["data-loss"])

    def test_a_failure_in_reach_sets_critical_review(self):
        report = build(["templates/a.md"])
        self.assertEqual((report.route, report.profile), ("code", "critical-review"))
        self.assertTrue(report.escalated)

    def test_contract_change_sets_critical_review(self):
        report = build(["docs/d.md"], contract_change=True)
        self.assertEqual(report.profile, "critical-review")
        self.assertTrue(report.contract_change)
        self.assertEqual(report.in_reach, [])

    def test_without_either_the_profile_is_the_routes(self):
        report = build(["docs/d.md"], route="docs")
        self.assertEqual((report.route, report.profile), ("docs", "default"))
        self.assertFalse(report.escalated)

    def test_an_unknown_route_is_a_usage_error_naming_it(self):
        with self.assertRaisesRegex(blast_radius.UsageError, "ops"):
            build(["docs/d.md"], route="ops")

    def test_a_route_is_required_when_a_table_is_set(self):
        with self.assertRaisesRegex(blast_radius.UsageError, "--route"):
            build(["docs/d.md"], route=None)

    def test_without_a_route_table_no_route_is_needed(self):
        report = build(["docs/d.md"], route=None, cfg=config(routes={}))
        self.assertEqual((report.route, report.profile), ("none", "default"))

    def test_without_a_route_table_a_given_route_is_still_unknown(self):
        with self.assertRaisesRegex(blast_radius.UsageError, "code"):
            build(["docs/d.md"], route="code", cfg=config(routes={}))

    def test_no_failure_list_is_not_none_in_reach(self):
        report = build(["templates/a.md"], cfg=config(failures=()))
        self.assertIsNone(report.in_reach)
        self.assertFalse(report.escalated)

    def test_none_in_reach_is_an_empty_list(self):
        self.assertEqual(build(["docs/d.md"]).in_reach, [])

    def test_overlaps_are_those_that_involve_the_item_and_the_draft_replaces_the_open_one(self):
        other = blast_radius.WorkItem("#7", "typed-issue", [Citation("scripts/a.py", 10, 20)], "")
        stale = blast_radius.WorkItem("#5", "typed-issue", [Citation("docs/d.md")], "")
        third = blast_radius.WorkItem("#8", "typed-issue", [Citation("scripts/a.py", 12, 14)], "")
        draft_files = [Citation("scripts/a.py", 15, 25)]
        report = blast_radius.build_report("#5", draft_files, [other, stale, third], 0,
                                           config(), route="code")
        self.assertEqual([o.items for o in report.overlaps],
                         [("#5", "#7"), ("#5", "#8")])
        self.assertEqual(report.counts, blast_radius.Counts(2, 0, 0, 0))
        self.assertEqual(report.files, draft_files)

    def test_the_item_with_the_same_id_is_not_compared_with_itself(self):
        stale = blast_radius.WorkItem("#5", "typed-issue", [Citation("scripts/a.py")], "")
        report = build(["scripts/a.py"], items=[stale])
        self.assertEqual(report.overlaps, [])


class LoadConfigTest(unittest.TestCase):
    def test_routes_and_failures_are_read_from_the_context(self):
        context = ('[blast_radius.routes]\ndocs = "default"\n\n'
                   '[[blast_radius.irreversible_failures]]\nname = "data-loss"\n'
                   'outcome = "records are lost"\npaths = ["migrations/**"]\n')
        cfg = blast_radius.blast_config(tomllib.loads(context))
        self.assertEqual(cfg.routes, {"docs": "default"})
        self.assertEqual(cfg.failures, [blast_radius.Failure("data-loss", "records are lost",
                                                             ["migrations/**"])])

    def test_a_context_without_the_section_has_nothing_set(self):
        cfg = blast_radius.blast_config({})
        self.assertEqual((cfg.routes, cfg.failures), ({}, []))

    def test_table_routes_give_their_profile_and_their_paths(self):
        context = ('[blast_radius.routes]\ndocs = "default"\n'
                   'code = { profile = "implementation", paths = ["scripts/**", "*.py"] }\n'
                   'lib = { profile = "implementation" }\n')
        cfg = blast_radius.blast_config(tomllib.loads(context))
        self.assertEqual(cfg.routes, {"docs": "default", "code": "implementation",
                                      "lib": "implementation"})
        self.assertEqual(cfg.route_paths, {"docs": [], "code": ["scripts/**", "*.py"], "lib": []})

    def test_a_context_without_routes_has_no_route_paths(self):
        self.assertEqual(blast_radius.blast_config({}).route_paths, {})


ROUTE_TABLE = """
[blast_radius.routes]
docs = "default"

[[blast_radius.irreversible_failures]]
name = "data-loss"
outcome = "records are lost"
paths = ["migrations/**"]
"""


class ErrorOutputTest(unittest.TestCase):
    """Every error is printed escaped, on one line (FR-002)."""

    def run_main(self, files, *args, command="collisions"):
        root, directory = make_repo(files)
        self.addCleanup(directory.cleanup)
        set_origin_main(root)
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = blast_radius.main([command, *args], root=root)
        return code, out.getvalue(), err.getvalue()

    def test_a_bad_route_name_is_printed_escaped_on_one_line_and_cut(self):
        for name, shown in (
            ("a\\nb", "'a\\nb'"),
            ("a\\u001bb", "'a\\x1bb'"),
            ("A" * 100, "'" + "A" * 76 + "..."),
        ):
            with self.subTest(name=name):
                table = f'\n[blast_radius.routes]\n"{name}" = "default"\n'
                code, out, err = self.run_main({"project-context.toml": CONTEXT + table,
                                                "agent-definitions/agents.toml": AGENTS})
                self.assertEqual((code, out), (1, ""))
                self.assertEqual(err, "Error: project-context.toml: blast_radius.routes: route name "
                                      f"{shown} must be lowercase words joined by hyphens\n")

    def test_an_unknown_key_is_printed_escaped_on_one_line_and_cut(self):
        for key, shown in (("a\\nb", "a\\nb"), ("a\\u001bb", "a\\x1bb"), ("k" * 100, "k" * 77 + "...")):
            with self.subTest(key=key):
                code, out, err = self.run_main(
                    {"project-context.toml": CONTEXT + f'\n[blast_radius]\n"{key}" = 1\n'})
                self.assertEqual((code, out), (1, ""))
                self.assertEqual(err, f"Error: project-context.toml: blast_radius.{shown} "
                                      "is not a known setting\n")

    def test_a_value_from_the_command_line_is_escaped(self):
        code, out, err = self.run_main({"project-context.toml": CONTEXT, "a.py": ""},
                                       "--item", "x\x1b[31m\ny")
        self.assertEqual((code, out), (1, ""))
        self.assertEqual(err, "Error: 'x\\x1b[31m\\ny' is not an issue number or a feature "
                              "directory such as specs/001-name\n")

    def test_a_read_error_from_gh_is_escaped_on_one_line_for_every_command(self):
        failing = SimpleNamespace(returncode=1, stdout="", stderr="bad\nthing \x1b[31m")
        with patch.object(blast_radius, "gh", return_value=failing):
            files = {"project-context.toml": CONTEXT, "a.py": "", "specs/001-x/plan.md": "# Plan\n"}
            for command, target in (("issue-block", "1"), ("plan-section", "specs/001-x")):
                code, out, err = self.run_main(files, target, "--files", "a.py", command=command)
                self.assertEqual((code, out), (2, ""), command)
                self.assertEqual(err, "Error: could not read the repository name: "
                                      "bad\\nthing \\x1b[31m\n", command)
            code, out, err = self.run_main({"project-context.toml": CONTEXT, "a.py": ""})
            self.assertEqual((code, out), (2, ""))
            self.assertEqual(err, "Error: could not read the repository name: bad\\nthing \\x1b[31m\n")
            code, out, err = self.run_main({"a.py": ""}, "--issue", "1", command="recheck")
            self.assertEqual((code, err), (2, ""))
            self.assertEqual(out, "Blast radius recheck could not run: could not read the "
                                  "repository name: bad\\nthing \\x1b[31m\n")


class LoadBlastConfigTest(unittest.TestCase):
    """The one loader: a bad file or section is a usage error (exit 1) naming the problem."""

    def load(self, files):
        root, directory = make_repo(files)
        self.addCleanup(directory.cleanup)
        return blast_radius.load_blast_config(root)

    def test_a_missing_project_context_has_nothing_set(self):
        cfg = self.load({"a.py": ""})
        self.assertEqual((cfg.routes, cfg.failures), ({}, []))

    def test_a_real_file_gives_its_routes_and_failures(self):
        cfg = self.load({"project-context.toml": CONTEXT + ROUTE_TABLE,
                         "agent-definitions/agents.toml": AGENTS})
        self.assertEqual(cfg.routes, {"docs": "default"})
        self.assertEqual([f.name for f in cfg.failures], ["data-loss"])

    def test_a_bad_section_is_a_usage_error_naming_it(self):
        with self.assertRaisesRegex(blast_radius.UsageError, "project-context.toml: .*blast_radius"):
            self.load({"project-context.toml": CONTEXT + "\n[blast_radius]\nroutes = 5\n",
                       "agent-definitions/agents.toml": AGENTS})

    def test_a_route_with_an_unknown_profile_is_a_usage_error(self):
        table = ROUTE_TABLE.replace('"default"', '"nope"')
        with self.assertRaisesRegex(blast_radius.UsageError, "nope"):
            self.load({"project-context.toml": CONTEXT + table,
                       "agent-definitions/agents.toml": AGENTS})

    def test_a_toml_error_is_a_usage_error_naming_the_file(self):
        with self.assertRaisesRegex(blast_radius.UsageError, "project-context.toml"):
            self.load({"project-context.toml": "not = [valid"})

    def test_a_missing_agents_file_is_a_usage_error_when_routes_are_set(self):
        with self.assertRaisesRegex(blast_radius.UsageError, "agents.toml"):
            self.load({"project-context.toml": CONTEXT + ROUTE_TABLE})

    def test_the_file_is_read_once(self):
        root, directory = make_repo({"project-context.toml": CONTEXT + ROUTE_TABLE,
                                     "agent-definitions/agents.toml": AGENTS})
        self.addCleanup(directory.cleanup)
        with patch.object(blast_radius.project_context, "load_context",
                          wraps=blast_radius.project_context.load_context) as load:
            blast_radius.load_blast_config(root)
        self.assertEqual(load.call_count, 1)


class TableRouteCommandsTest(unittest.TestCase):
    """`issue-block`, `plan-section` and `recheck` read only the profile of a table route."""

    TABLE_ROUTES = ROUTE_TABLE.replace(
        'docs = "default"', 'docs = { profile = "default", paths = ["docs/**", "*.md"] }')

    def output(self, routes_context, command, *args):
        root, directory = make_repo({
            "scripts/a.py": "", "docs/d.md": "",
            "project-context.toml": CONTEXT + routes_context,
            "agent-definitions/agents.toml": AGENTS,
            f"{FEATURE}/tasks.md": "- [ ] T001 Edit `scripts/a.py`\n",
            f"{FEATURE}/plan.md": "Plan\n\n" + COMPLEXITY,
        })
        self.addCleanup(directory.cleanup)
        set_origin_main(root)
        fake = FakeGitHub()
        fake.add_issue(1, "`scripts/a.py:10`", title="FIX: thing")
        fake.add_issue(5, "Plan")
        out, err = io.StringIO(), io.StringIO()
        with patch.object(blast_radius, "gh", fake), contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            code = blast_radius.main([command, *args], root=root)
        return code, out.getvalue(), err.getvalue()

    def test_each_command_gives_the_same_output_as_with_string_routes(self):
        for command, args in (
            ("issue-block", ("5", "--route", "docs", "--files", "scripts/a.py:10-20")),
            ("plan-section", (FEATURE, "--route", "docs", "--files", "scripts/a.py:10-20")),
            ("recheck", ("--feature", FEATURE)),
        ):
            with self.subTest(command):
                with_strings = self.output(ROUTE_TABLE, command, *args)
                with_tables = self.output(self.TABLE_ROUTES, command, *args)
                self.assertEqual(with_strings[0], 0, with_strings[2])
                self.assertEqual(with_tables, with_strings)


class CountsTextTest(unittest.TestCase):
    def test_counts_line_and_the_block_share_one_text(self):
        counts = blast_radius.Counts(9, 2, 3, 1)
        text = blast_radius.counts_text(counts)
        self.assertEqual(text, "9 issues and 2 features in progress "
                               "(3 name no files; skipped 1 from outside contributors)")
        self.assertEqual(blast_radius.counts_line(counts), f"Compared {text}.")


def block(files=("scripts/a.py",), items=(), skipped=0, cfg=None, **options):
    return blast_radius.render_block(build(files, items, skipped, cfg, **options)).split("\n")


class RenderBlockTest(unittest.TestCase):
    def test_a_block_with_nothing_in_reach(self):
        other = blast_radius.WorkItem("#7", "typed-issue", [Citation("scripts/a.py", 420, 431)], "")
        draft_cite = [Citation("scripts/a.py", 380, 388), Citation("scripts/test_a.py")]
        issues = [blast_radius.WorkItem(f"#{n}", "typed-issue", [] if n < 13 else [Citation("x")], "")
                  for n in range(10, 18)]
        features = [blast_radius.WorkItem(f"specs/00{n}-x", "feature", [Citation("x")], "")
                    for n in (1, 2)]
        report = blast_radius.build_report("#5", draft_cite, [other, *issues, *features],
                                           0, config(), route="code")
        self.assertEqual(blast_radius.render_block(report).split("\n"), [
            "## Blast radius",
            "",
            "- Irreversible failures: none in reach.",
            "- Files: `scripts/a.py:380-388`, `scripts/test_a.py`",
            "- Route: code · profile: implementation",
            "- Overlaps: #7 changes nearby lines in `scripts/a.py` (420-431): "
            "do one after the other",
            "- Compared: 9 issues and 2 features in progress "
            "(3 name no files; skipped 0 from outside contributors)",
            "",
            "<!-- blast-radius: route=code profile=implementation compared=11 -->",
        ])

    def test_a_failure_in_reach_is_first_and_the_escalation_line_follows_it(self):
        lines = block(["templates/a.md"])
        self.assertEqual(lines[2], "- Irreversible failure in reach: leak-to-template — "
                                   "a published file names this repository.")
        self.assertEqual(lines[3], "- Escalated: needs a `## Plan` section in this issue and a "
                                   "`critical-review` review before the branch starts.")
        self.assertEqual(lines[5], "- Route: code · profile: critical-review")
        self.assertTrue(lines[-1].startswith("<!-- blast-radius: route=code profile=critical-review"))

    def test_an_outcome_that_ends_in_a_full_stop_does_not_get_two(self):
        loss = blast_radius.Failure("data-loss", "records are lost.", ["migrations/**"])
        lines = block(["migrations/x.sql"], cfg=config(failures=[loss]))
        self.assertEqual(lines[2], "- Irreversible failure in reach: data-loss — records are lost.")

    def test_an_outcome_that_ends_in_punctuation_gets_no_full_stop(self):
        for ending in (".", "!", "?"):
            with self.subTest(ending=ending):
                loss = blast_radius.Failure("data-loss", f"records are lost{ending}", ["migrations/**"])
                lines = block(["migrations/x.sql"], cfg=config(failures=[loss]))
                self.assertEqual(
                    lines[2], f"- Irreversible failure in reach: data-loss — records are lost{ending}")

    def test_several_failures_get_one_bullet_each_before_the_escalation_line(self):
        lines = block(["templates/a.md", "migrations/x.sql"])
        self.assertTrue(lines[2].startswith("- Irreversible failure in reach: leak-to-template"))
        self.assertTrue(lines[3].startswith("- Irreversible failure in reach: data-loss"))
        self.assertTrue(lines[4].startswith("- Escalated:"))

    def test_contract_change_says_so_in_the_escalation_line(self):
        lines = block(["docs/d.md"], contract_change=True)
        self.assertEqual(lines[2], "- Irreversible failures: none in reach.")
        self.assertEqual(lines[3], "- Escalated: shared contract changes; needs a `## Plan` section "
                                   "in this issue and a `critical-review` review before the "
                                   "branch starts.")

    def test_no_list_set(self):
        lines = block(["docs/d.md"], cfg=config(failures=()))
        self.assertEqual(lines[2], "- Irreversible failures: no list set.")
        self.assertNotIn("none in reach", "\n".join(lines))

    def test_no_route_table_gives_route_none_and_profile_default(self):
        lines = block(["docs/d.md"], route=None, cfg=config(routes={}))
        self.assertIn("- Route: none · profile: default", lines)
        self.assertEqual(lines[-1], "<!-- blast-radius: route=none profile=default compared=0 -->")

    def test_overlaps_are_joined_with_a_semicolon_or_none(self):
        a = blast_radius.WorkItem("#7", "typed-issue", [Citation("scripts/a.py", 1, 5)], "")
        b = blast_radius.WorkItem("#8", "typed-issue", [Citation("scripts/a.py")], "")
        lines = block(items=[a, b])
        overlaps = next(line for line in lines if line.startswith("- Overlaps:"))
        self.assertEqual(overlaps, "- Overlaps: #7 changes the same file `scripts/a.py`: "
                                   "fine in parallel, expect merge conflicts; "
                                   "#8 changes the same file `scripts/a.py`: "
                                   "fine in parallel, expect merge conflicts")
        self.assertIn("- Overlaps: none", block())

    def test_a_root_file_is_cited_with_a_leading_dot_slash(self):
        for citation, text in ((Citation("README.md"), "- Files: `./README.md`"),
                               (Citation("README.md", 3, 9), "- Files: `./README.md:3-9`"),
                               (Citation("README.md", 4, 4), "- Files: `./README.md:4`"),
                               (Citation("scripts/a.py", 4, 4), "- Files: `scripts/a.py:4`")):
            with self.subTest(text=text):
                report = blast_radius.build_report("#5", [citation], [], 0, config(), route="code")
                self.assertIn(text, blast_radius.render_block(report))

    def test_a_rendered_root_file_reads_back_as_the_root_file(self):
        tracked = ["README.md", "scripts/README.md"]
        for citation in (Citation("README.md"), Citation("README.md", 3, 9)):
            with self.subTest(citation=citation):
                report = blast_radius.build_report("#5", [citation], [], 0, config(), route="code")
                files = next(line for line in blast_radius.render_block(report).splitlines()
                             if line.startswith("- Files:"))
                self.assertEqual(blast_radius.extract_citations(files, tracked), [citation])

    def test_an_overlap_line_names_a_root_file_with_a_leading_dot_slash(self):
        a = blast_radius.WorkItem("#7", "typed-issue", [Citation("README.md")], "")
        b = blast_radius.WorkItem("#8", "typed-issue", [Citation("README.md")], "")
        self.assertIn("#8 changes the same file `./README.md`", "\n".join(block(items=[a, b], files=["README.md"])))

    def test_a_single_line_file_is_cited_as_one_number(self):
        report = blast_radius.build_report("#5", [Citation("a.py", 7, 7)], [], 0, config(),
                                           route="code")
        self.assertIn("- Files: `./a.py:7`", blast_radius.render_block(report))

    def test_the_provenance_line_is_the_last_line_and_counts_compared(self):
        items = [blast_radius.WorkItem(f"#{n}", "typed-issue", [], "") for n in range(10, 14)]
        items.append(blast_radius.WorkItem("specs/001-x", "feature", [], ""))
        lines = block(items=items, skipped=2)
        self.assertEqual(lines[-1],
                         "<!-- blast-radius: route=code profile=implementation compared=5 -->")


BLOCK = "\n".join([
    "## Blast radius",
    "",
    "- Irreversible failures: none in reach.",
    "- Files: `scripts/a.py`",
    "- Route: docs · profile: default",
    "- Overlaps: none",
    "- Compared: 0 issues and 0 features in progress (0 name no files; skipped 0 from outside contributors)",
    "",
    "<!-- blast-radius: route=docs profile=default compared=0 -->",
])
OLD_BLOCK = BLOCK.replace("scripts/a.py", "scripts/old.py").replace("route=docs", "route=code")


def not_well_formed(body):
    bounds, reason = blast_radius.classify_block(body.split("\n"))
    return bool(bounds) and reason is not None


def count_blocks(body):
    return body.count("\n## Blast radius\n") + body.startswith("## Blast radius\n")


class ReplaceBlockTest(unittest.TestCase):
    def replaced(self, body):
        return blast_radius.replace_block(body, BLOCK)

    def test_an_existing_block_is_replaced_and_the_rest_is_unchanged_byte_for_byte(self):
        before, after = "Intro é\r\n\r\nmore\r\n\r\n", "\r\n\r\nAfter\t \r\n"
        self.assertEqual(self.replaced(before + OLD_BLOCK + after), before + BLOCK + after)

    def test_a_body_with_no_block_gets_it_appended(self):
        for body, expected in (("", BLOCK), ("text", f"text\n\n{BLOCK}"),
                               ("text\n", f"text\n\n{BLOCK}"), ("text\n\n", f"text\n\n{BLOCK}")):
            with self.subTest(body=body):
                self.assertEqual(self.replaced(body), expected)

    def test_writing_twice_gives_exactly_one_block(self):
        once = self.replaced("Intro\n\n- [ ] task\n")
        twice = self.replaced(once)
        self.assertEqual(once, twice)
        self.assertEqual(count_blocks(twice), 1)

    def test_a_stray_heading_earlier_in_the_body_is_left_alone(self):
        body = f"## Blast radius\n\nhand typed\n\nMiddle\n\n{OLD_BLOCK}\n\nEnd"
        result = self.replaced(body)
        self.assertEqual(result, f"## Blast radius\n\nhand typed\n\nMiddle\n\n{BLOCK}\n\nEnd")

    def test_a_heading_with_no_provenance_line_after_it_is_left_alone_and_the_block_appended(self):
        body = "## Blast radius\n\nhand typed\n"
        self.assertEqual(self.replaced(body), f"{body}\n{BLOCK}")

    def test_a_provenance_line_with_no_heading_before_it_is_left_alone(self):
        body = "text\n<!-- blast-radius: route=code profile=default compared=1 -->\n"
        self.assertEqual(self.replaced(body), f"{body}\n{BLOCK}")

    def test_a_heading_before_the_last_provenance_line_only_counts_when_outside_a_fence(self):
        for fence in ("```", "~~~", "````", "  ```"):
            with self.subTest(fence=fence):
                body = f"{fence}\n{OLD_BLOCK}\n{fence.strip()}\ntail\n"
                self.assertEqual(self.replaced(body), f"{body}\n{BLOCK}")

    def test_a_fenced_example_does_not_hide_the_real_block_after_it(self):
        example = f"```\n{OLD_BLOCK}\n```"
        real = OLD_BLOCK.replace("old.py", "real.py")
        self.assertEqual(self.replaced(f"{example}\n\n{real}\n"), f"{example}\n\n{BLOCK}\n")

    def test_only_the_heading_or_only_the_provenance_line_in_a_fence_is_not_a_block(self):
        provenance = "<!-- blast-radius: route=code profile=default compared=1 -->"
        for body in (f"## Blast radius\n\ntext\n```\n{provenance}\n```\n",
                     f"```\n## Blast radius\n```\ntext\n{provenance}\n"):
            with self.subTest(body=body):
                self.assertEqual(self.replaced(body), f"{body}\n{BLOCK}")

    def test_a_longer_fence_is_not_closed_by_a_shorter_one_and_an_unclosed_fence_runs_on(self):
        body = f"````\n```\n{OLD_BLOCK}\n```\n````\n"
        self.assertEqual(self.replaced(body), f"{body}\n{BLOCK}")
        unclosed = f"```\n{OLD_BLOCK}\n"
        self.assertEqual(self.replaced(unclosed), f"{unclosed}```\n\n{BLOCK}")  # closed, then the block

    def test_a_backtick_fence_with_a_backtick_in_its_info_string_is_not_a_fence(self):
        body = f"``` a`b\n{OLD_BLOCK}\n"
        self.assertEqual(self.replaced(body), f"``` a`b\n{BLOCK}\n")

    def test_the_last_provenance_line_wins_and_earlier_blocks_stay(self):
        first = OLD_BLOCK.replace("old.py", "first.py")
        second = OLD_BLOCK.replace("old.py", "second.py")
        self.assertEqual(self.replaced(f"{first}\n\n{second}\n"), f"{first}\n\n{BLOCK}\n")

    def test_text_outside_the_bounded_block_is_never_removed(self):
        body = "Top\n## Notes\nkeep\n" + OLD_BLOCK + "\n## After\nkeep too\n"
        result = self.replaced(body)
        self.assertTrue(result.startswith("Top\n## Notes\nkeep\n"))
        self.assertTrue(result.endswith("\n## After\nkeep too\n"))

    def test_the_heading_and_provenance_line_must_stand_alone_on_their_line(self):
        body = "see ## Blast radius\n<!-- blast-radius: route=a profile=b compared=1 --> trailing\n"
        self.assertEqual(self.replaced(body), f"{body}\n{BLOCK}")

    def test_a_body_that_ends_inside_a_fence_gets_the_fence_closed_before_the_block(self):
        for fence, closing in (("```", "```"), ("~~~", "~~~"), ("````", "````")):
            with self.subTest(fence=fence):
                body = f"{fence}\nexample\n"
                once = self.replaced(body)
                self.assertEqual(once, f"{body}{closing}\n\n{BLOCK}")
                lines = once.split("\n")
                self.assertEqual(blast_radius.classify_block(lines)[0][0], lines.index("## Blast radius"))
                self.assertEqual(self.replaced(once), once)
                self.assertEqual(count_blocks(self.replaced(once)), 1)

    def test_an_open_fence_without_a_final_line_break_is_closed_on_its_own_line(self):
        self.assertEqual(self.replaced("```\nexample"), f"```\nexample\n```\n\n{BLOCK}")

    def test_a_crlf_body_that_ends_in_a_blank_line_gets_no_extra_blank_line(self):
        self.assertEqual(self.replaced("text\r\n\r\n"), f"text\r\n\r\n{BLOCK}")
        self.assertEqual(self.replaced("text\r\n"), f"text\r\n\n{BLOCK}")

    def test_a_line_separator_character_in_the_body_is_not_a_line_break(self):
        before = "a b\x0bc\x1cd\n\n"
        self.assertEqual(self.replaced(before + OLD_BLOCK), before + BLOCK)

    def assert_left_in_place(self, body):
        result = self.replaced(body)
        self.assertTrue(result.startswith(body), result)
        self.assertTrue(result.endswith(BLOCK), result)
        self.assertEqual(result.count("<!-- blast-radius:"), body.count("<!-- blast-radius:") + 1)
        self.assertTrue(not_well_formed(body))
        again = self.replaced(result)  # the new block is well formed, so a second write replaces it
        self.assertEqual(again, result)
        self.assertFalse(not_well_formed(result))

    def test_a_provenance_line_pasted_lower_in_the_body_leaves_the_author_text_in_place(self):
        provenance = OLD_BLOCK.splitlines()[-1]
        body = f"## Blast radius\n\n- Files: `scripts/old.py`\n\nMy own notes\n\n{provenance}\n"
        self.assert_left_in_place(body)

    def test_a_hand_added_line_inside_the_block_leaves_the_block_in_place(self):
        body = OLD_BLOCK.replace("- Overlaps: none", "- Overlaps: none\n- Note: by hand")
        self.assert_left_in_place(f"Intro\n\n{body}\n\nEnd\n")

    def test_an_authors_bullet_list_between_a_block_and_a_stray_provenance_line_is_kept(self):
        provenance = OLD_BLOCK.splitlines()[-1]
        body = f"{OLD_BLOCK}\n\n- buy milk\n- walk dog\n\n{provenance.replace('route=code', 'route=x')}\n"
        result = self.replaced(body)
        self.assertIn("- buy milk\n- walk dog\n", result)
        self.assertTrue(result.startswith(body))
        self.assertTrue(not_well_formed(body))

    def test_blank_lines_with_whitespace_or_a_carriage_return_are_well_formed(self):
        for blank in ("", " \t", "\r"):
            with self.subTest(blank=repr(blank)):
                body = OLD_BLOCK.replace("\n\n", f"\n{blank}\n")
                self.assertFalse(not_well_formed(body))
                self.assertEqual(self.replaced(body), BLOCK)

    def test_every_issue_block_opening_is_well_formed(self):
        for opening in ("- Irreversible failure in reach: x", "- Irreversible failures: none",
                        "- Escalated: x", "- Files: x", "- Route: x", "- Overlaps: x",
                        "- Compared: x"):
            with self.subTest(opening=opening):
                body = OLD_BLOCK.replace("- Overlaps: none", opening)
                self.assertEqual(self.replaced(body), BLOCK)

    def test_a_crlf_block_is_replaced_and_a_crlf_block_with_a_hand_line_is_left(self):
        crlf = OLD_BLOCK.replace("\n", "\r\n")
        self.assertEqual(self.replaced(f"a\r\n\r\n{crlf}\r\n"), f"a\r\n\r\n{BLOCK}\r\n")
        extra = crlf.replace("- Files:", "extra\r\n- Files:")
        self.assert_left_in_place(f"a\r\n\r\n{extra}\r\n")

    def test_the_note_is_only_for_a_pair_that_is_not_well_formed(self):
        self.assertFalse(not_well_formed("text"))
        self.assertFalse(not_well_formed("## Blast radius\n\nhand typed\n"))
        self.assertFalse(not_well_formed(OLD_BLOCK))

    def test_a_lone_carriage_return_is_a_line_break_so_the_text_after_it_is_not_deleted(self):
        provenance = OLD_BLOCK.splitlines()[-1]
        body = ("## Blast radius\n\n- Files: x\rSECRET author paragraph\r\r## Plan\rkeep me\n\n"
                f"{provenance}\n")
        self.assertTrue(not_well_formed(body))
        result = self.replaced(body)
        self.assertTrue(result.startswith(body))
        self.assertIn("SECRET author paragraph", result)
        self.assertTrue(result.endswith(BLOCK))

    def test_a_fence_opened_after_a_lone_carriage_return_hides_the_pair(self):
        provenance = OLD_BLOCK.splitlines()[-1]
        body = f"a\r```\n## Blast radius\n\n- Files: x\n\n{provenance}\n```"
        result = self.replaced(body)
        self.assertTrue(result.startswith(body))
        self.assertTrue(result.endswith(BLOCK))
        self.assertEqual(result.count("<!-- blast-radius:"), 2)
        self.assertEqual(self.replaced(result), result)  # the appended block stays replaceable

    def test_a_fence_closed_after_a_lone_carriage_return_ends_the_fence(self):
        body = f"```\nexample\r```\n{OLD_BLOCK}\n"
        self.assertEqual(self.replaced(body), f"```\nexample\r```\n{BLOCK}\n")

    def test_a_trailing_carriage_return_alone_is_still_well_formed(self):
        self.assertEqual(self.replaced(OLD_BLOCK.replace("\n", "\r\n")), BLOCK)

    def test_a_body_that_ends_inside_an_html_comment_gets_the_comment_closed_before_the_block(self):
        # the closing form of research R8: a blank line, then a `<!-- -->` line
        for body, closing in (("Fix X\n<!-- template note", "\n\n<!-- -->\n\n"),
                              ("Fix X\n<!-- template note\n", "\n<!-- -->\n\n"),
                              ("a\r\n<!-- note\r\n", "\n<!-- -->\n\n"),
                              ("<!-- one --> text\n   <!-- two", "\n\n<!-- -->\n\n")):
            with self.subTest(body=body):
                once = self.replaced(body)
                self.assertEqual(once, f"{body}{closing}{BLOCK}")
                lines = once.split("\n")
                self.assertEqual(blast_radius.classify_block(lines), ((len(lines) - 9, len(lines) - 1), None))
                self.assertEqual(self.replaced(once), once)  # the next write replaces it
                self.assertEqual(count_blocks(self.replaced(once)), 1)

    def test_an_open_comment_above_a_block_hides_it_so_a_visible_block_is_added_then_settles(self):
        body = f"Fix\n<!-- note\n\n{OLD_BLOCK}\n"
        self.assertTrue(not_well_formed(body))
        once = self.replaced(body)
        self.assertEqual(once, f"{body}\n{BLOCK}")  # the old provenance line closes the comment
        self.assertFalse(not_well_formed(once))
        self.assertEqual(self.replaced(once), once)  # the second run replaces the new block
        self.assertEqual(self.replaced(once.replace(BLOCK, OLD_BLOCK)), once)

    def test_a_closed_comment_above_a_block_does_not_stop_the_replacement(self):
        self.assertEqual(self.replaced(f"<!-- note -->\n{OLD_BLOCK}\n"), f"<!-- note -->\n{BLOCK}\n")

    def test_a_closed_html_comment_changes_nothing(self):
        body = "<!-- note -->\ntext\n"
        self.assertEqual(self.replaced(body), f"{body}\n{BLOCK}")

    def test_a_comment_marker_inside_a_fence_is_ignored(self):
        body = "```\n<!-- not a comment\n```\ntext\n"
        self.assertEqual(self.replaced(body), f"{body}\n{BLOCK}")

    def test_a_fence_line_does_not_count_while_a_comment_is_open_and_a_comment_does_not_in_a_fence(self):
        # was: "the fence is closed first, then the comment" for "<!-- note\n```\nexample\n"; now the
        # fence line inside the open comment is plain comment text, so only the comment is closed
        body = "<!-- note\n```\nexample\n"
        self.assertEqual(self.replaced(body), f"{body}\n<!-- -->\n\n{BLOCK}")
        self.assertEqual(self.replaced("```\n<!-- note\n"), f"```\n<!-- note\n```\n\n{BLOCK}")

    def test_only_a_comment_opener_not_closed_on_its_line_and_outside_code_opens_one(self):
        for body in ("`<!--` in a code span\n", "``a ` <!-- b`` text\n", "<!-- one --> text\n",
                     "text <!-- a --> more\n", "```\n<!-- fenced\n```\n",
                     "~~~\n<!-- fenced\n~~~\n", "<!-- one -->\n"):
            with self.subTest(body=body):
                self.assertFalse(blast_radius.comment_is_open(body.split("\n")))
                self.assertEqual(self.replaced(body), f"{body}\n{BLOCK}")
        for body in ("text <!-- note\n", "    <!-- indented\n", "<!-- one --> text <!-- two\n",
                     "- item <!-- note\n", "> <!-- quoted\n", "<!-- note\n", " <!-- note\n",
                     "   <!-- note\n", "<!--note", "an unmatched ` then <!-- note\n",
                     "`a` <!-- note\n"):
            with self.subTest(body=body):
                self.assertTrue(blast_radius.comment_is_open(body.split("\n")))

    def test_a_comment_stays_open_until_a_line_containing_the_closer_and_that_line_may_open_it(self):
        self.assertFalse(blast_radius.comment_is_open(["<!-- one line -->"]))
        self.assertTrue(blast_radius.comment_is_open(["<!-- a", "b", "c"]))
        self.assertFalse(blast_radius.comment_is_open(["<!-- a", "b", "c --> text"]))
        self.assertFalse(blast_radius.comment_is_open(["<!-- a", "b", "-->", "<!-- c -->"]))
        self.assertTrue(blast_radius.comment_is_open(["<!-- a", "-->", "<!-- c"]))

    def test_a_fence_opened_inside_an_open_comment_does_not_hide_the_block_after_it(self):
        body = f"<!-- note\n```\n-->\n{OLD_BLOCK}\nAfter\n"
        self.assertEqual(self.replaced(body), f"<!-- note\n```\n-->\n{BLOCK}\nAfter\n")

    def test_a_comment_after_a_closed_fence_opens_and_a_fenced_closer_is_ignored(self):
        self.assertTrue(blast_radius.comment_is_open("```\ncode\n```\n<!-- note".split("\n")))
        self.assertTrue(blast_radius.comment_is_open("<!-- note\n```\n-->\nx\n<!-- again".split("\n")))
        self.assertFalse(blast_radius.comment_is_open("<!-- note\n```\n-->\n```\n<!-- hidden".split("\n")))

    def test_classify_block_says_why_a_block_is_left_in_place(self):
        classify = lambda body: blast_radius.classify_block(body.split("\n"))
        self.assertEqual(classify("text"), (None, None))
        self.assertEqual(classify(OLD_BLOCK)[1], None)
        hand = OLD_BLOCK.replace("- Overlaps: none", "hand")
        self.assertEqual(classify(hand)[1], blast_radius.NOT_WELL_FORMED)
        self.assertEqual(classify(f"<!-- note\n\n{OLD_BLOCK}")[1], blast_radius.HIDDEN)
        # both: not well formed wins
        self.assertEqual(classify(f"<!-- note\n\n{hand}")[1], blast_radius.NOT_WELL_FORMED)

    def test_an_unwell_formed_block_with_an_open_fence_gets_the_fence_closed(self):
        body = OLD_BLOCK.replace("- Overlaps: none", "hand") + "\n```\nexample\n"
        self.assertEqual(self.replaced(body), f"{body}```\n\n{BLOCK}")


class OpenCommentRuleTest(unittest.TestCase):
    """The open-comment rule of research R8 (#220): one state, each line read left to right."""

    def replaced(self, body):
        return blast_radius.replace_block(body, BLOCK)

    def is_open(self, text):
        return blast_radius.comment_is_open(text.split("\n"))

    def classify(self, body):
        return blast_radius.classify_block(body.split("\n"))[1]

    def assert_hidden_then_settles(self, opener):
        """`opener` leaves a comment open above an old block: the block is left in place, the new
        block goes after a visible closer, and a second write replaces it."""
        body = f"{opener}\n\n{OLD_BLOCK}\n-->\n"
        self.assertEqual(self.classify(body), blast_radius.HIDDEN)
        once = self.replaced(body)
        self.assertTrue(once.startswith(body))
        self.assertTrue(once.endswith(BLOCK))
        self.assertEqual(self.replaced(once), once)
        self.assertEqual(count_blocks(once), 2)
        self.assertIsNone(self.classify(once))
        return once

    # -- what opens a comment ----------------------------------------------------------------

    def test_a_provenance_line_and_a_mid_line_comment_open_nothing(self):
        for text in (OLD_BLOCK, "text <!-- a --> text", "<!-- a --> <!-- b -->", "<!--x-->"):
            with self.subTest(text=text):
                self.assertFalse(self.is_open(text))

    def test_a_stray_comment_opener_in_plain_text_counts_as_open(self):
        for text in ("see <!-- here", "a <!-- b --> c <!-- d", "plain <!--"):
            with self.subTest(text=text):
                self.assertTrue(self.is_open(text))
        body = f"see <!-- here\n\n{OLD_BLOCK}\n"
        self.assertEqual(self.classify(body), blast_radius.HIDDEN)  # a needless block, never hidden

    def test_code_spans_are_matched_backtick_runs_on_one_line(self):
        self.assertFalse(self.is_open("`<!--`"))
        self.assertFalse(self.is_open("``<!-- ` -->``"))
        self.assertFalse(self.is_open("a `b` ``c <!-- d`` e"))
        self.assertTrue(self.is_open("`<!--` and `a` <!-- b"))
        self.assertTrue(self.is_open("`a\n<!-- b`"))  # no span across lines: `a opens none
        self.assertTrue(self.is_open("`` a ` <!-- b"))  # the double run has no partner of its length
        self.assertTrue(self.is_open("one ` two <!-- three"))

    def test_a_comment_inside_a_fence_opens_nothing(self):
        self.assertFalse(self.is_open("```\n<!-- a\n```"))
        self.assertFalse(self.is_open("~~~~\n<!-- a\n~~~\n~~~~"))
        self.assertTrue(self.is_open("```\n<!-- a\n```\n<!-- b"))

    # -- line comments -----------------------------------------------------------------------

    def test_a_line_comment_closes_at_the_first_closer_and_ignores_what_it_hides(self):
        self.assertTrue(self.is_open("<!-- a\nb"))
        self.assertFalse(self.is_open("<!-- a\nb --> c"))
        self.assertFalse(self.is_open("<!-- a\n<!-- b\n-->"))  # the inner `<!--` does not count
        self.assertFalse(self.is_open("<!-- a\n```\n-->"))  # nor does a fence line
        self.assertFalse(self.is_open("<!-- a\n`\n-->"))  # nor a backtick
        self.assertFalse(self.is_open("<!-- a\n\n\n-->"))  # blank lines do not close it

    def test_a_comment_after_a_closed_one_on_the_same_line_is_not_a_line_comment(self):
        self.assertTrue(self.is_open("<!-- a --> <!-- b\n-->"))

    # -- other comments ----------------------------------------------------------------------

    def test_a_comment_opened_after_text_stays_open_through_later_closer_lines(self):
        for opener in ("> <!-- note", "- <!-- note", "* <!-- note", "1. <!-- note", "  <!-- note",
                       "    <!-- note", "<div>\n<!-- note", "  <div>\n<!-- note",
                       "<div>\n  <!-- note", "</div>\n<!-- note", "<div>\ntext\n<!-- note",
                       "<!-- a --> <!-- note", "> <!-- note\n\nmore text"):
            with self.subTest(opener=opener):
                self.assertTrue(self.is_open(opener))
                self.assertTrue(self.is_open(f"{opener}\n-->"))
                self.assertTrue(self.is_open(f"{opener}\nb\n-->\nc\n-->"))

    def test_a_blank_line_ends_the_html_block_so_a_comment_after_it_is_a_line_comment(self):
        self.assertFalse(self.is_open("<div>\n\n<!-- note\n-->"))
        self.assertTrue(self.is_open("<div>\n<!-- note\n-->"))
        self.assertTrue(self.is_open("<span>\n<!-- note\n-->"))
        self.assertFalse(self.is_open("<!-- x -->\n<!-- note\n-->"))  # `<!--` is not a tag
        self.assertFalse(self.is_open("a < b\n<!-- note\n-->"))

    def test_fences_and_code_spans_still_count_while_it_is_open(self):
        self.assertTrue(self.is_open("> <!-- a\n```\n-->\n```"))  # the fenced `-->` is code
        self.assertTrue(self.is_open("> <!-- a\n```\n<!-- -->\n```\n"))
        self.assertTrue(self.is_open("> <!-- a\n`<!-- b -->`"))
        marker = blast_radius.scan("> <!-- a\n```\ncode".split("\n"))
        self.assertEqual(marker[2], "```")  # the fence is open at the end, inside the comment

    def test_a_comment_inside_it_that_is_not_a_line_comment_is_ignored(self):
        self.assertTrue(self.is_open("> <!-- a\ntext <!-- b -->\n-->"))
        self.assertTrue(self.is_open("> <!-- a\n  <!-- b -->"))
        self.assertTrue(self.is_open("> <!-- a\n- <!-- b\n"))

    def test_a_line_comment_outside_fences_and_spans_closes_it(self):
        for closer in ("<!-- -->", "<!-- blast-radius: route=a profile=b compared=1 -->",
                       "<!-- note\nmore\n-->", "<!-- note\n-->"):
            with self.subTest(closer=closer):
                self.assertFalse(self.is_open(f"> <!-- a\n\n{closer}"))
        # the state then follows the line comment from its `<!--` on
        self.assertTrue(self.is_open("> <!-- a\n\n<!-- note\nmore"))
        self.assertTrue(self.is_open("> <!-- a\n\n<!-- -->  <!-- b"))
        self.assertFalse(self.is_open("> <!-- a\n\n<!-- note\n--> <!-- b -->"))

    def test_a_mid_line_comment_does_not_close_it(self):
        self.assertTrue(self.is_open("> <!-- a\ntext <!-- b --> text"))
        self.assertTrue(self.is_open("> <!-- a\n\n  <!-- b -->"))
        self.assertTrue(self.is_open("> <!-- a\n\nx <!-- b -->"))

    def test_a_closer_line_inside_a_fence_does_not_close_it(self):
        self.assertTrue(self.is_open("> <!-- a\n```\n<!-- -->\n```"))
        self.assertTrue(self.is_open("> <!-- a\n~~~\n<!-- -->\n~~~"))
        self.assertFalse(self.is_open("> <!-- a\n```\n<!-- -->\n```\n\n<!-- -->"))

    def test_a_closer_line_inside_a_code_span_does_not_close_it(self):
        self.assertTrue(self.is_open("> <!-- a\n`<!-- b -->`"))

    # -- hidden blocks and the render cases of research R8 ------------------------------------

    def test_a_block_under_any_of_these_is_hidden_left_in_place_and_a_new_block_is_added(self):
        for opener in ("> <!-- note", "<div>\n<!-- note", "  <div>\n<!-- note", "- item\n  <!-- note",
                       "  <!-- note", "- <!-- note", "<!-- a --> <!-- note", "text <!-- note"):
            with self.subTest(opener=opener):
                self.assert_hidden_then_settles(opener)

    def test_a_later_closer_line_leaves_the_heading_hidden_render_cases(self):
        # research R8, rendered through GitHub's Markdown API (#220): each stayed hidden
        for body in ("> <!--\n\n## Blast radius\n-->", "<div>\n<!--\n\n## Blast radius\n-->",
                     "- item\n  <!--\n\n## Blast radius\n-->",
                     "  <div>\n  <!--\n\n## Blast radius\n-->", "  <div>\n<!--\n\n## Blast radius\n-->",
                     "> <!--\n```\n<!-- -->\n```\n\n## Blast radius"):
            with self.subTest(body=body):
                lines = body.split("\n")
                self.assertTrue(blast_radius.scan(lines)[1][lines.index("## Blast radius")])

    def test_a_closer_line_makes_the_heading_visible_with_the_fence_closed_first_render_cases(self):
        self.assertEqual(self.replaced("> <!-- a\n```\ncode"),
                         f"> <!-- a\n```\ncode\n```\n\n<!-- -->\n\n{BLOCK}")
        for opener in ("> <!-- a", "<div>\n<!-- a", "- item\n  <!-- a", "  <div>\n  <!-- a"):
            with self.subTest(opener=opener):
                result = self.replaced(opener)
                self.assertEqual(result, f"{opener}\n\n<!-- -->\n\n{BLOCK}")
                lines = result.split("\n")
                self.assertFalse(blast_radius.scan(lines)[1][lines.index("## Blast radius")])

    def test_a_comment_opener_inside_an_open_line_comment_does_not_stop_its_closer(self):
        body = "<!-- a <!-- b\n-->\n\n" + OLD_BLOCK + "\n"
        self.assertIsNone(self.classify(body))
        self.assertEqual(self.replaced(body), body.replace(OLD_BLOCK, BLOCK))

    def test_a_line_comment_over_several_lines_closes_an_opener_after_a_quote_marker(self):
        body = "> <!-- a\n\n<!-- b\nc\n-->\n\n" + OLD_BLOCK + "\n"
        self.assertIsNone(self.classify(body))
        self.assertEqual(self.replaced(body), body.replace(OLD_BLOCK, BLOCK))

    def test_a_closed_comment_then_the_block_is_replaced_and_a_fenced_comment_is_ignored(self):
        for opener in ("<!-- a -->", "text <!-- a --> text", "```\n<!-- a\n```", "`<!--`"):
            with self.subTest(opener=opener):
                body = f"{opener}\n\n{OLD_BLOCK}\n"
                self.assertEqual(self.replaced(body), f"{opener}\n\n{BLOCK}\n")

    def test_the_provenance_line_of_an_older_block_closes_a_comment_for_the_block_after_it(self):
        body = f"> <!-- a\n\n{OLD_BLOCK}\n\n{OLD_BLOCK.replace('old', 'older')}\n"
        self.assertIsNone(self.classify(body))  # the last block follows a line comment that closed it

    def test_not_well_formed_wins_over_hidden(self):
        hand = OLD_BLOCK.replace("- Overlaps: none", "hand")
        self.assertEqual(self.classify(f"> <!-- a\n\n{hand}"), blast_radius.NOT_WELL_FORMED)

    # -- the end of the text ------------------------------------------------------------------

    def test_at_the_end_an_open_fence_is_closed_first_then_an_open_comment(self):
        self.assertEqual(self.replaced("> <!-- a\n```\ncode\n"),
                         f"> <!-- a\n```\ncode\n```\n\n<!-- -->\n\n{BLOCK}")
        self.assertEqual(self.replaced("~~~~ x\n> <!-- a"), f"~~~~ x\n> <!-- a\n~~~~\n\n{BLOCK}")
        self.assertEqual(self.replaced("```\n<!-- a\n"), f"```\n<!-- a\n```\n\n{BLOCK}")

    def test_the_closer_after_a_line_comment_is_a_line_comment_after_a_blank_line(self):
        for body in ("<!-- a", "<!-- a\n", "<div>\n<!-- a", "<div>\n<!-- a\n\n", "text <!-- a\n\nb",
                     "> <!-- a\n", "x\n<!-- a\n```"):
            with self.subTest(body=body):
                once = self.replaced(body)
                self.assertTrue(once.endswith(BLOCK))
                self.assertIn("\n\n<!-- -->\n\n", once)
                lines = once.split("\n")
                self.assertFalse(blast_radius.scan(lines)[1][lines.index("## Blast radius")])
                self.assertFalse(blast_radius.scan(lines)[3])

    def test_writing_twice_settles_on_one_block(self):
        for body in ("", "text", "<!-- a", "> <!-- a", "<div>\n<!-- a\n", "x <!-- a", "- <!-- a\n```\nx",
                     f"> <!-- a\n\n{OLD_BLOCK}", f"<div>\n<!-- a\n\n{OLD_BLOCK}\n-->\n"):
            with self.subTest(body=body):
                once = self.replaced(body)
                self.assertEqual(self.replaced(once), once)
                self.assertEqual(self.replaced(self.replaced(once)), once)

    def test_the_provenance_line_and_the_closer_are_line_comments_so_the_second_write_replaces(self):
        once = self.replaced("<div>\n<!-- a")
        self.assertEqual(count_blocks(once), 1)
        self.assertEqual(count_blocks(self.replaced(once)), 1)

    # -- plan.md lookups ----------------------------------------------------------------------

    def test_the_plan_files_line_lookup_ignores_a_section_inside_a_code_fence(self):
        section = "## Blast radius\n\n- Files: `scripts/a.py`\n\n" + BLOCK.splitlines()[-1]
        text = f"```\n## Blast radius\n\n- Files: `scripts/fenced.py`\n```\n\n{section}\n"
        self.assertEqual(blast_radius.blast_radius_files_line(text), "- Files: `scripts/a.py`")

    # -- review fixes: what counts as an HTML-block line, blank lines, short comment forms ------

    def test_a_tag_inside_a_fence_or_a_line_comment_does_not_start_an_html_block(self):
        fenced = f"```\n<div>\n```\n<!-- x\n```\n-->\n\n{OLD_BLOCK}\n"
        commented = f"<!--\n<div>\n-->\n<!-- y\n```\n-->\n\n{OLD_BLOCK}\n"
        for body in (fenced, commented):
            with self.subTest(body=body):
                self.assertIsNone(self.classify(body))
                self.assertEqual(self.replaced(body), body.replace(OLD_BLOCK, BLOCK))

    def test_only_spaces_and_tabs_make_a_line_blank_for_the_html_block(self):
        for line in ("\N{NO-BREAK SPACE}", "\f", "\v", " \N{NO-BREAK SPACE} "):
            with self.subTest(line=line):
                self.assertTrue(self.is_open(f"<div>\n{line}\n<!-- a\n-->"))
        self.assertFalse(self.is_open("<div>\n \t \n<!-- a\n-->"))  # spaces and tabs end the block

    # -- fence lines inside an HTML block (R8, #226) ---------------------------------------------

    HTML_FENCED = "text\n\n<div>\n```\n<!-- x\n```"  # GitHub: the fences are part of the block

    def test_fence_lines_in_an_html_block_do_not_count_so_a_comment_there_is_the_other_kind(self):
        self.assertTrue(self.is_open(self.HTML_FENCED))
        self.assertTrue(self.is_open(f"{self.HTML_FENCED}\n-->\nb\n-->"))  # no line comment
        self.assertTrue(self.is_open("<div>\n~~~\n<!-- x\n~~~"))
        self.assertTrue(self.is_open("<div>\r```\r<!-- x\r```"))  # a lone "\r" breaks lines
        self.assertIsNone(blast_radius.scan("<div>\n```\ncode".split("\n"))[2])

    def test_a_block_under_such_a_comment_is_left_in_place_and_a_second_write_settles(self):
        self.assert_hidden_then_settles(self.HTML_FENCED)

    def test_a_blank_line_and_a_comment_line_still_close_it(self):
        self.assertTrue(self.is_open(f"{self.HTML_FENCED}\n"))  # open before the closer
        self.assertFalse(self.is_open(f"{self.HTML_FENCED}\n\n<!-- -->"))
        self.assertFalse(self.is_open(f"{self.HTML_FENCED}\n \t\n<!-- -->"))
        body = f"{self.HTML_FENCED}\n\n<!-- -->\n\n{OLD_BLOCK}\n"
        self.assertIsNone(self.classify(body))
        self.assertEqual(self.replaced(body), body.replace(OLD_BLOCK, BLOCK))

    def test_fences_count_again_after_the_blank_line_that_ends_the_html_block(self):
        self.assertFalse(self.is_open("<div>\n\n```\n<!-- x\n```"))
        self.assertFalse(self.is_open("<div>\n```\n```\n\n```\n<!-- x\n```"))
        self.assertTrue(self.is_open("```\n```\n<div>\n```\n<!-- x\n```"))

    def test_a_tag_in_a_fence_or_a_line_comment_starts_no_range_where_fences_do_not_count(self):
        for text in ("```\n<div>\n```\n```\n<!-- x\n```", "<!--\n<div>\n-->\n```\n<!-- x\n```"):
            with self.subTest(text=text):
                self.assertFalse(self.is_open(text))

    def test_a_crlf_body_outside_the_block_stays_byte_for_byte(self):
        def crlf(text):
            return text.replace("\n", "\r\n")
        old = crlf(OLD_BLOCK)
        visible = f"<div>\r\n```\r\n<!-- x\r\n```\r\n\r\n<!-- -->\r\n\r\n{old}\r\nAfter\r\n"
        self.assertEqual(self.replaced(visible), visible.replace(old, BLOCK))
        hidden = f"<div>\r\n```\r\n<!-- x\r\n```\r\n\r\n{old}\r\n-->\r\n"
        self.assertEqual(self.classify(hidden), blast_radius.HIDDEN)
        once = self.replaced(hidden)
        self.assertTrue(once.startswith(hidden))
        self.assertEqual(self.replaced(once), once)

    def test_a_lone_carriage_return_is_a_line_break_for_the_html_block_and_a_closing_comment(self):
        self.assertTrue(self.is_open("<div>\r<!-- a\r-->"))
        self.assertFalse(self.is_open("> <!-- a\n\nx\r<!-- -->"))
        self.assertFalse(self.is_open("> <!-- a\n\n<!-- b\r-->"))

    def test_a_tab_before_a_comment_makes_it_the_other_kind_not_in_column_0(self):
        # R8: a line comment starts in column 0, and an HTML-block line after up to three spaces
        self.assertTrue(self.is_open("\t<!-- a\n-->"))

    def test_a_tab_before_a_tag_is_not_an_html_block_line_after_up_to_three_spaces(self):
        self.assertFalse(self.is_open("\t<div>\n<!-- a\n-->"))
        self.assertTrue(self.is_open("   <div>\n<!-- a\n-->"))

    def test_a_tag_line_directly_before_a_column_0_comment_does_not_let_it_close_the_other_kind(self):
        self.assertTrue(self.is_open("> <!-- a\n<div>\n<!-- -->"))

    def test_the_short_comment_forms_close_on_their_own_line_and_open_nothing(self):
        for text in ("<!-->", "<!--->", "x <!-->", "x <!--->"):
            with self.subTest(text=text):
                self.assertFalse(self.is_open(text))


class IssueBlockTest(unittest.TestCase):
    def setUp(self):
        self.root, directory = make_repo({
            "scripts/a.py": "", "scripts/b.py": "", "migrations/m.sql": "",
            "project-context.toml": CONTEXT + ROUTE_TABLE,
            "agent-definitions/agents.toml": AGENTS,
        })
        self.addCleanup(directory.cleanup)
        set_origin_main(self.root)
        self.fake = FakeGitHub()
        patcher = patch.object(blast_radius, "gh", self.fake)
        patcher.start()
        self.addCleanup(patcher.stop)

    def issue(self, number, body, title="CHORE: thing", **kwargs):
        self.fake.add_issue(number, body, title=title, **kwargs)

    def run_block(self, *args, number="5", files=("scripts/a.py:10-20",), route="docs"):
        argv = ["issue-block", number, *(["--route", route] if route else []),
                *(["--files", *files] if files else []), *args]
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = blast_radius.main(argv, root=self.root)
        return code, out.getvalue(), err.getvalue()

    def edits(self):
        return [call for call in self.fake.calls
                if call[:1] == ("api",) and call[1:3] == ("-X", "PATCH")]

    def test_without_apply_the_block_is_printed_and_nothing_is_written(self):
        self.issue(5, "Plan")
        code, out, _ = self.run_block()
        self.assertEqual(code, 0)
        self.assertTrue(out.startswith("## Blast radius\n"))
        self.assertIn("- Files: `scripts/a.py:10-20`", out)
        self.assertIn("- Route: docs · profile: default", out)
        self.assertEqual(self.fake.mutations(), [])
        self.assertEqual(self.fake.issues[5]["body"], "Plan")

    def test_the_files_are_a_draft_and_the_comparison_includes_it(self):
        self.issue(5, "`scripts/b.py`")  # the current body's citations are replaced by the draft
        self.issue(7, "`scripts/a.py:15-25`")
        self.issue(8, "`scripts/b.py`")
        code, out, _ = self.run_block()
        self.assertEqual(code, 0)
        self.assertIn("- Overlaps: #7 changes the same lines in `scripts/a.py` (15-25): "
                      "don't work on both at once\n", out)
        self.assertNotIn("#8", out)
        self.assertIn("- Compared: 2 issues and 0 features in progress", out)

    def test_apply_writes_the_body_once_with_a_body_file(self):
        self.issue(5, "Plan\n")
        code, out, _ = self.run_block("--apply")
        self.assertEqual(code, 0)
        self.assertEqual(len(self.edits()), 1)
        self.assertEqual(self.edits()[0][:4], ("api", "-X", "PATCH", f"{API}/issues/5"))
        self.assertEqual(self.edits()[0][4], "-F")
        self.assertTrue(self.edits()[0][5].startswith("body=@"))
        self.assertTrue(self.fake.issues[5]["body"].startswith("Plan\n\n## Blast radius\n"))
        self.assertTrue(self.fake.issues[5]["body"].rstrip().endswith(
            "<!-- blast-radius: route=docs profile=default compared=0 -->"))

    def test_the_write_targets_the_same_repository_path_as_the_reads(self):
        self.issue(5, "Plan\n")
        self.run_block("--apply")
        issue_paths = {call[-1] for call in self.fake.calls
                       if call[:1] == ("api",) and call[-1].endswith("/issues/5")}
        self.assertEqual(issue_paths, {f"{API}/issues/5"})
        self.assertEqual(len(self.edits()), 1)
        self.assertEqual(self.edits()[0][3], f"{API}/issues/5")
        self.assertNotIn(("issue", "edit"), [call[:2] for call in self.fake.calls])

    def test_a_body_that_looks_like_a_number_or_a_keyword_is_written_as_a_string(self):
        for text in ("123", "true", "null"):
            with self.subTest(text=text):
                self.fake.issues.clear()
                self.issue(5, text)
                blast_radius.write_issue_body(API, "5", text)
                self.assertEqual(self.fake.issues[5]["body"], text)

    def test_applying_twice_leaves_exactly_one_block(self):
        self.issue(5, "Plan\n")
        self.run_block("--apply")
        first = self.fake.issues[5]["body"]
        self.run_block("--apply")
        self.assertEqual(self.fake.issues[5]["body"], first)
        self.assertEqual(count_blocks(first), 1)

    def test_apply_replaces_a_block_in_place_and_keeps_the_rest(self):
        self.issue(5, f"Before\r\n\r\n{OLD_BLOCK}\r\n\r\nAfter\r\n")
        self.run_block("--apply")
        body = self.fake.issues[5]["body"]
        self.assertTrue(body.startswith("Before\r\n\r\n## Blast radius\n"))
        self.assertTrue(body.endswith("\r\n\r\nAfter\r\n"))
        self.assertEqual(count_blocks(body), 1)

    def hand_edited_body(self):
        return "Before\n\n" + OLD_BLOCK.replace("- Overlaps: none", "- Overlaps: none\nby hand") + "\n"

    def test_a_block_with_lines_the_command_did_not_write_is_left_and_a_note_is_printed(self):
        body = self.hand_edited_body()
        self.issue(5, body)
        code, _, err = self.run_block("--apply")
        self.assertEqual(code, 0)
        self.assertEqual(err, "The existing Blast radius block in #5 has lines the command did not "
                              "write, so it was left in place and a new block was added.\n")
        written = self.fake.issues[5]["body"]
        self.assertTrue(written.startswith(body))
        self.assertEqual(written.count("<!-- blast-radius:"), 2)

    def test_the_note_says_would_be_added_without_apply_and_nothing_is_written(self):
        self.issue(5, self.hand_edited_body())
        code, _, err = self.run_block()
        self.assertEqual(code, 0)
        self.assertEqual(err, "The existing Blast radius block in #5 has lines the command did not "
                              "write, so it was left in place and a new block would be added.\n")
        self.assertEqual(self.fake.mutations(), [])

    def test_a_failed_write_does_not_claim_the_block_was_added(self):
        self.issue(5, self.hand_edited_body())
        self.fake.fail_on = lambda args: args[1:3] == ("-X", "PATCH")
        code, _, err = self.run_block("--apply")
        self.assertEqual(code, 2)
        self.assertNotIn("was added", err)
        self.assertTrue(err.startswith("Error: Could not write the Blast radius block to #5: "))

    def hidden_body(self):
        # a well-formed block whose heading is under a comment still open there (its own
        # provenance line is what closes the comment)
        return f"Plan\n<!-- note\n\n{OLD_BLOCK}\n"

    def test_a_hidden_block_gets_its_own_note_and_a_new_block(self):
        body = self.hidden_body()
        self.issue(5, body)
        code, _, err = self.run_block("--apply")
        self.assertEqual(code, 0)
        self.assertEqual(err, "The existing Blast radius block in #5 may be hidden under an HTML comment "
                              "left open above it, so it was left in place and a new block was added.\n")
        written = self.fake.issues[5]["body"]
        self.assertTrue(written.startswith(body))
        self.assertEqual(written.count("<!-- blast-radius:"), 2)

    def test_a_hidden_block_says_would_be_added_without_apply(self):
        self.issue(5, self.hidden_body())
        code, _, err = self.run_block()
        self.assertEqual(code, 0)
        self.assertEqual(err, "The existing Blast radius block in #5 may be hidden under an HTML comment "
                              "left open above it, so it was left in place and a new block "
                              "would be added.\n")
        self.assertEqual(self.fake.mutations(), [])

    def test_a_block_that_is_both_hand_edited_and_hidden_gets_the_not_well_formed_note(self):
        self.issue(5, "Plan\n<!-- note\n\n" + OLD_BLOCK.replace("- Overlaps: none", "hand") + "\n")
        _, _, err = self.run_block()
        self.assertEqual(err, "The existing Blast radius block in #5 has lines the command did not "
                              "write, so it was left in place and a new block would be added.\n")

    def outsider(self, **kwargs):
        self.issue(5, "Plan", **{"author": "stranger", "author_association": "NONE", **kwargs})

    def test_apply_on_an_issue_from_outside_the_project_exits_1_and_writes_nothing(self):
        for name, kwargs in (("none", {}), ("contributor", dict(author_association="CONTRIBUTOR")),
                             ("maintainer label", dict(labels=["Epic", "Story", "Planning"])),
                             ("first timer", dict(author_association="FIRST_TIME_CONTRIBUTOR"))):
            with self.subTest(name):
                self.outsider(**kwargs)
                code, out, err = self.run_block("--apply")
                self.assertEqual(code, 1)
                self.assertEqual(out, "")
                self.assertEqual(err, "Error: #5 was opened by someone outside the project, so its "
                                      "body was not changed. File a typed issue owned by the project "
                                      "that links to #5, and write the block there.\n")
                self.assertEqual(self.fake.mutations(), [])

    def test_without_apply_an_outsiders_issue_gets_the_block_and_a_note_and_exit_0(self):
        self.outsider(labels=["Epic"])
        code, out, err = self.run_block()
        self.assertEqual(code, 0)
        self.assertTrue(out.startswith("## Blast radius\n"))
        self.assertEqual(err, "#5 was opened by someone outside the project, so --apply would not "
                              "change it.\n")
        self.assertEqual(self.fake.mutations(), [])

    def test_a_dry_run_on_an_outsiders_issue_leaves_out_the_would_be_added_note(self):
        for body in (self.hidden_body(), self.hand_edited_body()):
            with self.subTest(body=body):
                self.issue(5, body, author="stranger", author_association="NONE")
                code, out, err = self.run_block()
                self.assertEqual(code, 0)
                self.assertTrue(out.startswith("## Blast radius\n"))
                self.assertEqual(err, "#5 was opened by someone outside the project, so --apply "
                                      "would not change it.\n")

    def test_a_bot_or_an_insider_may_be_written_whatever_the_labels(self):
        for author, association in (("github-actions[bot]", "NONE"), ("some-app[bot]", "NONE"),
                                    ("pat", "OWNER"), ("pat", "MEMBER"), ("pat", "COLLABORATOR")):
            with self.subTest(author=author, association=association):
                self.issue(5, "Plan", author=author, author_association=association)
                code, out, err = self.run_block("--apply")
                self.assertEqual((code, err), (0, ""))
                self.assertIn("## Blast radius", self.fake.issues[5]["body"])

    def test_a_body_that_changed_after_it_was_read_is_not_overwritten(self):
        self.issue(5, "Plan")
        reads = []

        def edit_in_the_meantime(args):
            if args[:1] == ("api",) and args[-1].endswith("/issues/5"):
                reads.append(args)
                if len(reads) == 2:  # the read just before writing
                    self.fake.issues[5]["body"] = "Plan, edited by someone else"

        self.fake.before_call = edit_in_the_meantime
        code, out, err = self.run_block("--apply")
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        self.assertEqual(err, "Error: #5 changed after it was read, so nothing was written. "
                              "Run the command again.\n")
        self.assertEqual(self.edits(), [])
        self.assertEqual(self.fake.issues[5]["body"], "Plan, edited by someone else")

    def test_the_body_is_read_again_just_before_writing_and_an_unchanged_body_is_written(self):
        self.issue(5, "Plan")
        self.run_block("--apply")
        reads = [call for call in self.fake.calls
                 if call[:1] == ("api",) and call[-1].endswith("/issues/5")]
        self.assertEqual(len(reads), 2)
        self.assertEqual(len(self.edits()), 1)

    def test_a_failed_write_exits_2_with_the_cause_and_prints_nothing_on_stdout(self):
        self.issue(5, "Plan")
        self.fake.fail_on = lambda args: args[1:3] == ("-X", "PATCH")
        code, out, err = self.run_block("--apply")
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        self.assertEqual(err, "Error: Could not write the Blast radius block to #5: "
                              "simulated failure\n")

    def test_with_apply_the_block_is_printed_after_the_write_succeeded(self):
        self.issue(5, "Plan")
        edits_when_printed = []
        real_print = print

        def printing(*args, **kwargs):
            if kwargs.get("file") is None:
                edits_when_printed.append(len(self.edits()))
            real_print(*args, **kwargs)

        with patch("builtins.print", printing):
            code, out, _ = self.run_block("--apply")
        self.assertEqual(code, 0)
        self.assertTrue(edits_when_printed and all(count == 1 for count in edits_when_printed))
        self.assertTrue(out.startswith("## Blast radius\n"))
        self.assertIn("Wrote the Blast radius block to #5.", out)

    def test_a_well_formed_block_or_none_prints_no_note(self):
        for body in ("Plan", f"Plan\n\n{OLD_BLOCK}\n"):
            with self.subTest(body=body):
                self.issue(5, body)
                _, _, err = self.run_block("--apply")
                self.assertEqual(err, "")

    def test_usage_shows_the_optional_route(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), self.assertRaises(SystemExit):
            blast_radius.main(["issue-block", "--help"], root=self.root)
        self.assertIn("[--route ROUTE]", out.getvalue())

    def test_the_body_file_is_removed_and_the_body_never_reaches_a_command_line(self):
        self.issue(5, "$(touch /tmp/x) `id` ; \"quoted\"")
        self.run_block("--apply")
        edit = self.edits()[0]
        self.assertFalse(Path(edit[5].removeprefix("body=@")).exists())
        self.assertEqual(len(edit), 6)
        self.assertFalse(any("$(touch" in str(part) for part in edit))

    def test_the_body_is_read_after_the_open_items(self):
        self.issue(5, "Plan")
        self.run_block("--apply")
        reads = [call for call in self.fake.calls if call[:1] == ("api",)]
        listing = next(i for i, call in enumerate(reads) if "issues?state=open" in " ".join(call))
        body = next(i for i, call in enumerate(reads) if call[-1].endswith("/issues/5"))
        self.assertLess(listing, body)
        self.assertLess(body, next(i for i, call in enumerate(self.fake.calls)
                                   if call[1:3] == ("-X", "PATCH")))

    def test_a_closed_issue_is_still_found_when_the_body_is_read_last(self):
        self.issue(5, "Plan", state="closed")
        code, _, err = self.run_block("--apply")
        self.assertEqual(code, 1)
        self.assertIn("#5", err)
        self.assertEqual(self.edits(), [])

    def test_leading_zeros_in_the_issue_number_are_dropped(self):
        self.issue(5, "Plan")
        code, out, _ = self.run_block("--apply", number="005")
        self.assertEqual(code, 0)
        self.assertEqual(self.edits()[0][3], f"{API}/issues/5")
        self.assertIn("Wrote the Blast radius block to #5.", out)

    def test_a_failed_write_is_not_a_read_error_and_still_exits_2(self):
        self.assertFalse(issubclass(blast_radius.WriteError, blast_radius.ReadError))
        self.issue(5, "Plan")
        self.fake.fail_on = lambda args: args[1:3] == ("-X", "PATCH")
        code, _, err = self.run_block("--apply")
        self.assertEqual(code, 2)
        self.assertTrue(err.startswith("Error: Could not write the Blast radius block to #5: "))

    def test_a_range_wider_than_forty_lines_is_cited_as_the_whole_file_with_a_note(self):
        self.issue(5, "Plan")
        code, out, err = self.run_block(files=("scripts/a.py:1-100", "scripts/b.py:1-40"))
        self.assertEqual(code, 0)
        self.assertIn("- Files: `scripts/a.py`, `scripts/b.py:1-40`", out)
        self.assertEqual(err, "Note: scripts/a.py:1-100 is wider than 40 lines, so it is "
                              "cited as the whole file.\n")

    def with_shared_names(self):
        """Track a root README.md next to docs/README.md, and dup.py in two folders."""
        root, directory = make_repo({
            "README.md": "", "docs/README.md": "", "scripts/tool.py": "", "scripts/a.py": "",
            "a/dup.py": "", "b/dup.py": "",
            "project-context.toml": CONTEXT + ROUTE_TABLE,
            "agent-definitions/agents.toml": AGENTS,
        })
        self.addCleanup(directory.cleanup)
        set_origin_main(root)
        self.root = root

    def test_a_root_file_whose_name_other_folders_share_is_accepted_as_written(self):
        self.with_shared_names()
        self.issue(5, "Plan")
        for entry, cited in (("README.md", "`./README.md`"), ("README.md:3-9", "`./README.md:3-9`"),
                             ("./README.md", "`./README.md`"), ("README.md.", "`./README.md`")):
            with self.subTest(entry=entry):
                code, out, err = self.run_block(files=(entry,))
                self.assertEqual(code, 0, err)
                self.assertIn(f"- Files: {cited}", out)
                self.assertNotIn("docs/README.md", out)

    def test_a_bare_name_that_is_not_a_root_file_must_still_be_unique(self):
        self.with_shared_names()
        self.issue(5, "Plan")
        code, out, err = self.run_block(files=("dup.py",))
        self.assertEqual((code, out), (1, ""))
        self.assertIn("not exactly one tracked file", err)
        code, out, err = self.run_block(files=("tool.py:2-4",))
        self.assertEqual(code, 0, err)
        self.assertIn("- Files: `scripts/tool.py:2-4`", out)

    def test_a_file_given_twice_is_cited_once(self):
        self.issue(5, "Plan")
        for files in (("scripts/a.py", "scripts/a.py"),
                      ("scripts/a.py:10-20", "scripts/a.py:10-20")):
            with self.subTest(files=files):
                _, out, _ = self.run_block(files=files)
                self.assertIn(f"- Files: `{files[0]}`\n", out)

    def test_a_bare_file_and_its_range_are_both_kept_so_the_class_stays_same_lines(self):
        self.issue(5, "Plan")
        self.issue(7, "`scripts/a.py:12-14`")
        for files in (("scripts/a.py", "scripts/a.py:10-20"), ("scripts/a.py:10-20", "scripts/a.py")):
            with self.subTest(files=files):
                _, out, _ = self.run_block(files=files)
                self.assertIn(f"- Files: `{files[0]}`, `{files[1]}`\n", out)
                self.assertIn("#7 changes the same lines in `scripts/a.py` (12-14)", out)

    def test_two_ranges_of_one_file_are_both_kept(self):
        self.issue(5, "Plan")
        _, out, _ = self.run_block(files=("scripts/a.py:1-5", "scripts/a.py:30-35"))
        self.assertIn("- Files: `scripts/a.py:1-5`, `scripts/a.py:30-35`\n", out)

    def test_the_body_file_is_removed_when_the_write_fails(self):
        self.issue(5, "Plan")
        self.fake.fail_on = lambda args: args[1:3] == ("-X", "PATCH")
        code, _, err = self.run_block("--apply")
        self.assertEqual(code, 2)
        self.assertIn("#5", err)
        self.assertFalse(Path(self.edits()[0][5].removeprefix("body=@")).exists())

    def test_a_failure_in_reach_names_it_and_escalates(self):
        self.issue(5, "Plan")
        code, out, _ = self.run_block(files=("migrations/m.sql",))
        self.assertEqual(code, 0)
        self.assertIn("- Irreversible failure in reach: data-loss — records are lost.", out)
        self.assertIn("- Route: docs · profile: critical-review", out)

    def test_in_reach_and_contract_change_options(self):
        self.issue(5, "Plan")
        code, out, _ = self.run_block("--in-reach", "data-loss", "--contract-change")
        self.assertEqual(code, 0)
        self.assertIn("- Irreversible failure in reach: data-loss", out)
        self.assertIn("shared contract changes", out)
        code, _, err = self.run_block("--in-reach", "nope")
        self.assertEqual(code, 1)
        self.assertIn("nope", err)

    def test_usage_errors_exit_1_and_write_nothing(self):
        self.issue(5, "Plan")
        cases = {
            "unknown route": dict(route="ops"),
            "route missing": dict(route=None),
            "file not tracked": dict(files=("scripts/missing.py",)),
            "two files in one entry": dict(files=("scripts/a.py scripts/b.py",)),
            "not an issue number": dict(number="specs/001-x"),
        }
        for name, options in cases.items():
            with self.subTest(name):
                code, out, err = self.run_block("--apply", **options)
                self.assertEqual(code, 1, err)
                self.assertEqual(out, "")
                self.assertTrue(err.startswith("Error: "))
        self.assertEqual(self.fake.mutations(), [])

    def test_a_file_that_is_not_tracked_is_named(self):
        self.issue(5, "Plan")
        _, _, err = self.run_block(files=("scripts/missing.py",))
        self.assertIn("scripts/missing.py", err)

    def test_a_closed_missing_or_pull_request_number_exits_1(self):
        self.issue(5, "Plan", state="closed")
        self.fake.add_pull_request(9, "A pull request")
        for number in ("5", "404", "9"):
            with self.subTest(number=number):
                code, out, err = self.run_block("--apply", number=number)
                self.assertEqual(code, 1, err)
                self.assertEqual(out, "")
                self.assertIn(f"#{number}", err)
        self.assertEqual(self.fake.mutations(), [])

    def test_a_bad_blast_radius_section_exits_1(self):
        self.issue(5, "Plan")
        (self.root / "project-context.toml").write_text(CONTEXT + "\n[blast_radius]\nroutes = 5\n",
                                                        encoding="utf-8")
        code, _, err = self.run_block()
        self.assertEqual(code, 1)
        self.assertIn("project-context.toml", err)

    def test_an_issue_or_open_items_that_cannot_be_read_exit_2_and_write_nothing(self):
        self.issue(5, "Plan")
        for name, fail in (("the issue", lambda a: a[:1] == ("api",) and a[-1].endswith("/issues/5")),
                           ("the open items", lambda a: "issues?state=open" in " ".join(a))):
            with self.subTest(name):
                self.fake.fail_on = fail
                code, out, err = self.run_block("--apply")
                self.assertEqual(code, 2, err)
                self.assertEqual(out, "")
        self.fake.fail_on = None
        self.assertEqual(self.fake.mutations(), [])

    def test_unauthenticated_gh_exits_2(self):
        self.issue(5, "Plan")
        self.fake.unauthenticated = True
        code, _, _ = self.run_block("--apply")
        self.assertEqual(code, 2)
        self.assertEqual(self.edits(), [])


COMPARED_ZERO = "- Compared: 0 issues and 0 features in progress (0 name no files; skipped 0 from outside contributors)"
PLAN_SECTION = "\n".join([
    "## Blast radius",
    "",
    "No irreversible failure is in reach.",
    "- Files: `scripts/a.py`",
    "- Route: docs · profile: default",
    "- Overlaps: none",
    COMPARED_ZERO,
    "",
    "<!-- blast-radius: route=docs profile=default compared=0 -->",
])
OLD_SECTION = PLAN_SECTION.replace("scripts/a.py", "scripts/old.py").replace("route=docs", "route=code")
COMPLEXITY = "## Complexity Tracking\n\n| Violation | Why |\n"


def section(files=("scripts/a.py",), **options):
    return blast_radius.render_section(build(files, **options)).split("\n")


class RenderSectionTest(unittest.TestCase):
    def test_a_section_with_nothing_in_reach_starts_with_a_sentence(self):
        self.assertEqual("\n".join(section()), "\n".join([
            "## Blast radius",
            "",
            "No irreversible failure is in reach.",
            "- Files: `scripts/a.py`",
            "- Route: code · profile: implementation",
            "- Overlaps: none",
            COMPARED_ZERO,
            "",
            "<!-- blast-radius: route=code profile=implementation compared=0 -->",
        ]))

    def test_several_failures_in_reach_are_separate_paragraphs(self):
        two = config(failures=(LOSS, blast_radius.Failure("leak", "a secret leaks", ["scripts/**"])))
        lines = section(("migrations/m.sql", "scripts/a.py"), cfg=two, in_reach=["data-loss", "leak"])
        self.assertEqual(lines[2:6], [
            "Irreversible failure in reach: data-loss — a migration deletes records.",
            "",
            "Irreversible failure in reach: leak — a secret leaks.",
            "- Escalated: needs a `critical-review` review of this plan before the branch starts.",
        ])

    def test_a_failure_in_reach_is_a_sentence_and_the_escalation_names_the_plan(self):
        lines = section(("migrations/m.sql",))
        self.assertEqual(lines[2], "Irreversible failure in reach: data-loss — a migration deletes records.")
        self.assertEqual(lines[3], "- Escalated: needs a `critical-review` review of this plan before "
                                   "the branch starts.")
        self.assertIn("- Route: code · profile: critical-review", lines)

    def test_a_contract_change_escalates_with_its_reason(self):
        lines = section(contract_change=True)
        self.assertEqual(lines[2], "No irreversible failure is in reach.")
        self.assertEqual(lines[3], "- Escalated: shared contract changes; needs a `critical-review` "
                                   "review of this plan before the branch starts.")

    def test_without_a_list_the_sentence_says_so(self):
        lines = section(cfg=config(failures=()))
        self.assertEqual(lines[2], "No irreversible-failure list is set.")
        self.assertNotIn("Escalated", "\n".join(lines))

    def test_the_provenance_line_is_last_and_the_other_bullets_match_the_block(self):
        lines = section()
        self.assertTrue(lines[-1].startswith("<!-- blast-radius: route=code profile=implementation"))
        self.assertEqual([line for line in lines if line.startswith("- ")],
                         [line for line in block() if line.startswith("- ") and "Irreversible" not in line])


class ReplaceSectionTest(unittest.TestCase):
    def replaced(self, body):
        return blast_radius.replace_section(body, PLAN_SECTION)

    def test_a_section_goes_before_a_complexity_tracking_heading(self):
        self.assertEqual(self.replaced(f"Intro\n\n{COMPLEXITY}"),
                         f"Intro\n\n{PLAN_SECTION}\n\n{COMPLEXITY}")

    def test_without_that_heading_it_goes_to_the_end(self):
        self.assertEqual(self.replaced("Intro\n"), f"Intro\n\n{PLAN_SECTION}")
        self.assertEqual(self.replaced(""), PLAN_SECTION)

    def test_a_heading_in_a_fence_or_a_comment_does_not_count(self):
        for name, body in (("fence", f"Intro\n\n```\n{COMPLEXITY}```\n"),
                           ("tilde fence", f"Intro\n\n~~~\n{COMPLEXITY}~~~\n"),
                           ("comment", f"Intro\n\n<!--\n{COMPLEXITY}-->\n")):
            with self.subTest(name):
                self.assertEqual(self.replaced(body), f"{body}\n{PLAN_SECTION}")

    def test_a_heading_after_a_closed_fence_and_comment_counts(self):
        body = f"```\nx\n```\n\n<!--\nnote\n-->\n\n{COMPLEXITY}"
        self.assertEqual(self.replaced(body), body.replace(COMPLEXITY, f"{PLAN_SECTION}\n\n{COMPLEXITY}"))

    def test_the_end_of_the_text_closes_an_open_fence_then_an_open_comment(self):
        self.assertEqual(self.replaced("Intro\n\n````\ncode"),
                         f"Intro\n\n````\ncode\n````\n\n{PLAN_SECTION}")
        self.assertEqual(self.replaced("Intro\n\n<!-- note"),
                         f"Intro\n\n<!-- note\n\n<!-- -->\n\n{PLAN_SECTION}")
        self.assertEqual(self.replaced("Intro\n\n- <!-- note\n\n```\ncode"),
                         f"Intro\n\n- <!-- note\n\n```\ncode\n```\n\n<!-- -->\n\n{PLAN_SECTION}")

    def test_an_existing_section_is_replaced_in_place_even_above_the_heading(self):
        before, after = "Intro\r\n\r\n", f"\r\n\r\n{COMPLEXITY}\r\nEnd\t\r\n"
        self.assertEqual(self.replaced(before + OLD_SECTION + after), before + PLAN_SECTION + after)
        below = f"{COMPLEXITY}\n{OLD_SECTION}\n"
        self.assertEqual(self.replaced(below), f"{COMPLEXITY}\n{PLAN_SECTION}\n")

    def test_the_plan_line_openings_are_well_formed(self):
        for first in ("No irreversible failure is in reach.", "No irreversible-failure list is set.",
                      "Irreversible failure in reach: data-loss — a migration deletes records.",
                      "No irreversible failure is in reach.\r"):
            with self.subTest(first):
                old = OLD_SECTION.replace("No irreversible failure is in reach.", first)
                self.assertEqual(self.replaced(f"A\n\n{old}\n"), f"A\n\n{PLAN_SECTION}\n")

    def test_a_sentence_with_extra_text_or_a_hand_added_line_is_not_well_formed(self):
        for name, old in (
            ("extra text", OLD_SECTION.replace("in reach.", "in reach. Really.")),
            ("other sentence", OLD_SECTION.replace("No irreversible failure is in reach.", "Fine.")),
            ("hand line", OLD_SECTION.replace("- Overlaps: none", "- Overlaps: none\nby hand")),
        ):
            with self.subTest(name):
                body = f"A\n\n{old}\n"
                self.assertEqual(self.replaced(body), f"{body}\n{PLAN_SECTION}")

    def test_a_section_left_in_place_gets_the_new_one_after_it_not_before_a_heading_above(self):
        old = OLD_SECTION.replace("- Overlaps: none", "- Overlaps: none\nby hand")
        for name, body, expected in (
            ("heading above", f"{COMPLEXITY}\n{old}\n",
             f"{COMPLEXITY}\n{old}\n\n{PLAN_SECTION}"),
            ("heading below", f"A\n\n{old}\n\n{COMPLEXITY}",
             f"A\n\n{old}\n\n{PLAN_SECTION}\n\n{COMPLEXITY}"),
        ):
            with self.subTest(name):
                self.assertEqual(self.replaced(body), expected)

    def test_a_hidden_section_is_left_in_place_and_the_new_one_is_visible(self):
        body = f"A\n<!-- note\n\n{OLD_SECTION}\n\n{COMPLEXITY}"
        again = self.replaced(body)
        self.assertTrue(again.startswith(body.split(COMPLEXITY)[0]))
        self.assertEqual(again.count("<!-- blast-radius:"), 2)
        self.assertEqual(blast_radius.classify_block(
            again.split("\n"), blast_radius.PLAN_SECTION_OPENINGS, blast_radius.PLAN_SECTION_LINES)[1],
            None)

    def test_writing_twice_settles_on_one_section(self):
        old = OLD_SECTION.replace("- Overlaps: none", "- Overlaps: none\nby hand")
        for name, body in (("empty", ""), ("heading", f"Intro\n\n{COMPLEXITY}"),
                           ("left in place above heading", f"{COMPLEXITY}\n{old}\n"),
                           ("left in place below heading", f"{old}\n\n{COMPLEXITY}"),
                           ("open fence", "x\n```\ny"), ("open comment", "x\n<!-- y")):
            with self.subTest(name):
                once = self.replaced(body)
                twice = self.replaced(once)
                self.assertEqual(twice, once)
                self.assertEqual(once.count("<!-- blast-radius:"), 2 if "left in place" in name else 1)

    def test_the_last_section_is_the_one_a_files_line_is_read_from(self):
        body = self.replaced(f"{OLD_SECTION}\n\nhand\n\n{COMPLEXITY}")
        self.assertEqual(blast_radius.blast_radius_files_line(body), "- Files: `scripts/a.py`")


class PlanSectionTest(unittest.TestCase):
    PLAN = f"# Plan\n\nText\n\n{COMPLEXITY}"

    def setUp(self):
        self.root, directory = make_repo({
            "scripts/a.py": "", "scripts/b.py": "", "migrations/m.sql": "",
            "project-context.toml": CONTEXT + ROUTE_TABLE,
            "agent-definitions/agents.toml": AGENTS,
            f"{FEATURE}/plan.md": self.PLAN,
        })
        self.addCleanup(directory.cleanup)
        set_origin_main(self.root)
        self.fake = FakeGitHub()
        patcher = patch.object(blast_radius, "gh", self.fake)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.plan_path = self.root / FEATURE / "plan.md"

    def run_plan(self, *args, feature=FEATURE, files=("scripts/a.py:10-20",), route="docs"):
        argv = ["plan-section", feature, *(["--route", route] if route else []),
                *(["--files", *files] if files else []), *args]
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = blast_radius.main(argv, root=self.root)
        return code, out.getvalue(), err.getvalue()

    def plan(self):
        return self.plan_path.read_bytes().decode("utf-8")

    def set_plan(self, text):
        self.plan_path.write_bytes(text.encode("utf-8"))

    def test_without_apply_the_section_is_printed_and_nothing_is_written(self):
        code, out, err = self.run_plan()
        self.assertEqual((code, err), (0, ""))
        self.assertTrue(out.startswith("## Blast radius\n\nNo irreversible failure is in reach.\n"))
        self.assertIn("- Files: `scripts/a.py:10-20`", out)
        self.assertIn("- Route: docs · profile: default", out)
        self.assertEqual(self.plan(), self.PLAN)
        self.assertEqual(self.fake.mutations(), [])

    def test_the_item_is_the_feature_directory_and_its_open_item_is_replaced_by_the_draft(self):
        self.fake.add_issue(7, "`scripts/a.py:15-25`", title="FIX: thing")
        code, out, _ = self.run_plan()
        self.assertEqual(code, 0)
        self.assertIn("- Overlaps: #7 changes the same lines in `scripts/a.py` (15-25): "
                      "don't work on both at once", out)

    def test_files_is_required_and_the_route_is_checked(self):
        for kwargs in (dict(files=()), dict(route=""), dict(route="nope"), dict(files=("nope.py",))):
            with self.subTest(kwargs):
                code, out, err = self.run_plan(**kwargs)
                self.assertEqual((code, out), (1, ""))
                self.assertTrue(err.startswith("Error: "))
        self.assertEqual(self.plan(), self.PLAN)

    def test_a_failure_in_reach_is_written_with_the_escalation(self):
        code, out, _ = self.run_plan("--apply", files=("migrations/m.sql",))
        self.assertEqual(code, 0)
        for text in (out, self.plan()):
            self.assertIn("Irreversible failure in reach: data-loss — records are lost.\n", text)
            self.assertIn("- Escalated: needs a `critical-review` review of this plan before the "
                          "branch starts.\n", text)

    def test_without_a_list_the_sentence_says_so(self):
        (self.root / "project-context.toml").write_text(CONTEXT, encoding="utf-8")
        code, out, _ = self.run_plan(route="")
        self.assertEqual(code, 0)
        self.assertIn("\nNo irreversible-failure list is set.\n", out)
        self.assertIn("- Route: none · profile: default", out)

    def test_apply_writes_before_complexity_tracking_and_prints_after_the_write(self):
        code, out, err = self.run_plan("--apply")
        self.assertEqual((code, err), (0, ""))
        written = self.plan()
        head, tail = written.split("## Complexity Tracking")
        self.assertTrue(head.startswith("# Plan\n\nText\n\n## Blast radius\n"))
        self.assertTrue(head.endswith("compared=0 -->\n\n"))
        self.assertEqual("## Complexity Tracking" + tail, COMPLEXITY)
        self.assertTrue(out.startswith("## Blast radius\n"))
        self.assertTrue(out.endswith(f"Wrote the Blast radius section to {FEATURE}/plan.md.\n"))

    def test_apply_without_the_heading_appends_and_keeps_the_text(self):
        self.set_plan("# Plan\r\n\r\nText é\r\n")
        self.run_plan("--apply")
        written = self.plan()
        self.assertTrue(written.startswith("# Plan\r\n\r\nText é\r\n\n## Blast radius\n"))
        self.assertEqual(written.count("<!-- blast-radius:"), 1)

    def test_applying_twice_leaves_exactly_one_section(self):
        self.run_plan("--apply")
        first = self.plan()
        code, _, err = self.run_plan("--apply")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(self.plan(), first)
        self.assertEqual(first.count("## Blast radius"), 1)

    def test_apply_replaces_an_existing_section_in_place(self):
        self.set_plan(f"Before\r\n\r\n{OLD_SECTION}\r\n\r\n{COMPLEXITY}")
        self.run_plan("--apply")
        written = self.plan()
        self.assertTrue(written.startswith("Before\r\n\r\n## Blast radius\n"))
        self.assertTrue(written.endswith(f"\r\n\r\n{COMPLEXITY}"))
        self.assertEqual(written.count("<!-- blast-radius:"), 1)

    def hand_edited(self):
        return f"{COMPLEXITY}\n" + OLD_SECTION.replace("- Overlaps: none", "- Overlaps: none\nby hand") + "\n"

    def test_a_section_with_lines_the_command_did_not_write_is_left_with_a_note(self):
        body = self.hand_edited()
        self.set_plan(body)
        code, _, err = self.run_plan("--apply")
        self.assertEqual(code, 0)
        self.assertEqual(err, f"The existing Blast radius section in {FEATURE}/plan.md has lines the "
                              "command did not write, so it was left in place and a new section "
                              "was added.\n")
        written = self.plan()
        self.assertTrue(written.startswith(body))
        self.assertEqual(written.count("<!-- blast-radius:"), 2)
        self.assertTrue(written.index(COMPLEXITY) < written.index("compared=0 -->\n\n## Blast radius"))
        code, _, err = self.run_plan("--apply")
        self.assertEqual((code, err), (0, ""))  # the new section is the last one and is replaced
        self.assertEqual(self.plan().count("<!-- blast-radius:"), 2)

    def test_a_hidden_section_gets_its_own_note_and_without_apply_says_would_be_added(self):
        body = f"Plan\n<!-- note\n\n{OLD_SECTION}\n"
        self.set_plan(body)
        _, _, err = self.run_plan()
        self.assertEqual(err, f"The existing Blast radius section in {FEATURE}/plan.md may be hidden "
                              "under an HTML comment left open above it, so it was left in place and "
                              "a new section would be added.\n")
        self.assertEqual(self.plan(), body)
        _, _, err = self.run_plan("--apply")
        self.assertTrue(err.endswith("a new section was added.\n"))
        self.assertTrue(self.plan().startswith(body))

    def test_several_failures_are_written_and_a_second_apply_replaces_them_in_place(self):
        (self.root / "project-context.toml").write_text(
            CONTEXT + ROUTE_TABLE + '\n[[blast_radius.irreversible_failures]]\nname = "leak"\n'
            'outcome = "a secret leaks"\npaths = ["scripts/**"]\n', encoding="utf-8")
        both = ("--in-reach", "data-loss", "leak")
        code, _, _ = self.run_plan("--apply", *both, files=("migrations/m.sql", "scripts/a.py"))
        self.assertEqual(code, 0)
        first = self.plan()
        self.assertIn("Irreversible failure in reach: data-loss — records are lost.\n\n"
                      "Irreversible failure in reach: leak — a secret leaks.\n- Escalated:", first)
        code, _, err = self.run_plan("--apply", *both, files=("migrations/m.sql", "scripts/a.py"))
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(self.plan(), first)
        code, _, err = self.run_plan("--apply", "--in-reach", "leak", files=("scripts/a.py",))
        self.assertEqual((code, err), (0, ""))
        second = self.plan()
        self.assertEqual(second.count("<!-- blast-radius:"), 1)
        self.assertNotIn("data-loss", second)
        self.assertTrue(second.startswith("# Plan\n\nText\n\n## Blast radius\n"))

    def test_an_edit_made_while_reading_github_is_kept(self):
        edited = f"# Plan\n\nEdited meanwhile\n\n{COMPLEXITY}"
        self.fake.before_call = lambda args: self.set_plan(edited)
        code, _, err = self.run_plan("--apply")
        self.assertEqual((code, err), (0, ""))
        written = self.plan()
        self.assertTrue(written.startswith("# Plan\n\nEdited meanwhile\n\n## Blast radius\n"))
        self.assertTrue(written.endswith(f"\n\n{COMPLEXITY}"))

    def test_a_failed_write_leaves_plan_md_unchanged_and_exits_2(self):
        failures = (
            ("replacing", patch("os.replace", side_effect=OSError(13, "Permission denied"))),
            ("creating the temporary file",
             patch("tempfile.NamedTemporaryFile", side_effect=OSError(13, "Permission denied"))),
        )
        for name, failure in failures:
            with self.subTest(name):
                with failure:
                    code, out, err = self.run_plan("--apply")
                self.assertEqual((code, out), (2, ""))
                self.assertEqual(err, f"Error: Could not write the Blast radius section to "
                                      f"{FEATURE}/plan.md: Permission denied\n")
                self.assertEqual(self.plan(), self.PLAN)
                self.assertEqual(sorted(p.name for p in self.plan_path.parent.iterdir()), ["plan.md"])

    def test_a_missing_plan_md_or_feature_exits_1(self):
        self.plan_path.unlink()
        code, out, err = self.run_plan("--apply")
        self.assertEqual((code, out), (1, ""))
        self.assertIn(f"{FEATURE}/plan.md", err)
        code, out, err = self.run_plan("--apply", feature="specs/999-none")
        self.assertEqual((code, out), (1, ""))
        code, out, err = self.run_plan("--apply", feature="123")
        self.assertEqual((code, out), (1, ""))

    def test_usage_errors_read_nothing_from_github(self):
        self.run_plan(route="nope")
        self.assertEqual(self.fake.calls, [])

    def test_contract_change_option_writes_the_escalation_line_naming_the_contract(self):
        code, out, err = self.run_plan("--contract-change")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("- Escalated: shared contract changes; needs a `critical-review` review of "
                      "this plan before the branch starts.\n", out)

    def test_without_contract_change_the_plan_section_is_not_escalated(self):
        code, out, _ = self.run_plan()
        self.assertEqual(code, 0)
        self.assertNotIn("- Escalated:", out)


class ScanTextTest(unittest.TestCase):
    """What `scan_text` reads after a `-->` and which `-->` it closes at (#304, research R8)."""

    def scan(self, text, comment=None, html_block=False):
        return blast_radius.scan_text(text, comment, html_block)

    def test_a_comment_opened_right_after_a_closing_marker_is_seen(self):
        self.assertEqual(self.scan("<!-- a --><!-- b"), blast_radius.OTHER_COMMENT)
        self.assertEqual(self.scan("a --><!-- b", blast_radius.LINE_COMMENT),
                         blast_radius.OTHER_COMMENT)

    def test_a_code_span_right_after_a_closing_marker_still_hides_its_text(self):
        self.assertIsNone(self.scan("<!-- a -->`<!-- b`"))
        self.assertIsNone(self.scan("a -->`<!-- b`", blast_radius.LINE_COMMENT))

    def test_text_after_a_closing_marker_is_still_read_for_a_second_comment(self):
        self.assertEqual(self.scan("<!-- a --> <!-- b"), blast_radius.OTHER_COMMENT)
        self.assertEqual(self.scan("--> <!-- b", blast_radius.LINE_COMMENT),
                         blast_radius.OTHER_COMMENT)

    def test_a_code_span_does_not_end_the_reading_of_the_line(self):
        self.assertEqual(self.scan("`a` <!-- b"), blast_radius.OTHER_COMMENT)

    def test_a_line_comment_closes_at_the_first_marker_not_the_last(self):
        text = "a --> ` b --> <!-- c ` d"  # the code span after the first marker hides the opener
        self.assertIsNone(self.scan(text, blast_radius.LINE_COMMENT))

    def test_a_comment_closed_on_its_own_line_closes_at_the_first_marker_not_the_last(self):
        self.assertIsNone(self.scan("<!-- a --> ` b --> <!-- c ` d"))

    def test_a_line_comment_that_closes_at_the_start_of_a_line_is_closed(self):
        self.assertIsNone(self.scan("-->", blast_radius.LINE_COMMENT))
        self.assertIsNone(self.scan("--> text", blast_radius.LINE_COMMENT))

    def test_an_unclosed_comment_at_index_zero_is_a_line_comment_unless_in_an_html_block(self):
        self.assertEqual(self.scan("<!-- a"), blast_radius.LINE_COMMENT)
        self.assertEqual(self.scan("<!-- a", html_block=True), blast_radius.OTHER_COMMENT)
        self.assertEqual(self.scan("x <!-- a"), blast_radius.OTHER_COMMENT)
        self.assertEqual(self.scan("x<!-- a"), blast_radius.OTHER_COMMENT)

    def test_a_block_after_a_comment_closed_and_reopened_on_one_line_is_hidden(self):
        body = f"<!-- a --><!-- b\n\n{OLD_BLOCK}\n-->\n"
        self.assertEqual(blast_radius.classify_block(body.split("\n"))[1], blast_radius.HIDDEN)


class RecheckTest(unittest.TestCase):
    def setUp(self):
        self.root, directory = make_repo({
            "scripts/a.py": "", "scripts/b.py": "", "docs/d.md": "",
            f"{FEATURE}/tasks.md": "- [ ] T001 Edit `scripts/a.py`\n",
            f"{FEATURE}/plan.md": "Plan\n",
        })
        self.addCleanup(directory.cleanup)
        set_origin_main(self.root)
        self.fake = FakeGitHub()
        patcher = patch.object(blast_radius, "gh", self.fake)
        patcher.start()
        self.addCleanup(patcher.stop)

    def issue(self, number, body, title="FIX: thing", **kwargs):
        self.fake.add_issue(number, body, title=title, **kwargs)

    def recheck(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = blast_radius.main(["recheck", *args], root=self.root)
        return code, out.getvalue(), err.getvalue()

    def write(self, name, text):
        (self.root / FEATURE / name).write_text(text, encoding="utf-8")

    def test_feature_overlap_is_a_warning_with_the_counts_line_and_exit_0(self):
        self.issue(1, "`scripts/a.py:10`")
        code, out, _ = self.recheck("--feature", FEATURE)
        self.assertEqual(code, 0)
        self.assertEqual(out.splitlines(), [
            f"Warning: #1 and {FEATURE} change the same file `scripts/a.py`: fine in parallel, "
            "expect merge conflicts",
            COUNTS.format(1, 0, 0, 0),
        ])

    def test_feature_without_overlap_exits_0_and_says_so(self):
        self.issue(1, "`scripts/b.py`")
        code, out, _ = self.recheck("--feature", FEATURE)
        self.assertEqual(code, 0)
        self.assertEqual(out.splitlines(), ["No overlap.", COUNTS.format(1, 0, 0, 0)])

    def test_feature_reads_tasks_and_the_plan_files_line_from_the_working_tree(self):
        self.write("plan.md", "Plan mentions `docs/d.md`\n\n## Blast radius\n\n- Files: `scripts/b.py`\n")
        self.issue(1, "`scripts/b.py`")
        self.issue(2, "`docs/d.md`")
        self.issue(3, "`scripts/a.py`")
        _, out, _ = self.recheck("--feature", FEATURE)
        self.assertIn(f"#1 and {FEATURE}", out)
        self.assertIn(f"#3 and {FEATURE}", out)
        self.assertNotIn("#2", out)  # a path outside the Files line is not read once it exists

    def test_feature_plan_without_a_blast_radius_section_is_read_whole(self):
        self.write("plan.md", "Plan mentions `docs/d.md`\n")
        self.issue(2, "`docs/d.md`")
        _, out, _ = self.recheck("--feature", FEATURE)
        self.assertIn(f"#2 and {FEATURE}", out)

    def test_working_tree_draft_replaces_the_features_open_item(self):
        self.issue(8, phase_body(), title="Phase 1: x")
        self.fake.linked_branches[8] = ["phase-branch"]
        self.fake.files[("phase-branch", f"{FEATURE}/tasks.md")] = "`scripts/b.py`"  # an older draft
        self.issue(1, "`scripts/b.py`")
        code, out, _ = self.recheck("--feature", FEATURE)
        self.assertEqual(code, 0)
        self.assertEqual(out.splitlines(), ["No overlap.", COUNTS.format(1, 0, 0, 0)])

    def test_the_features_own_open_item_alone_is_nothing_compared(self):
        self.issue(8, phase_body(), title="Phase 1: x")
        code, out, _ = self.recheck("--feature", FEATURE)
        self.assertEqual(code, 0)
        self.assertEqual(out.splitlines(), [
            "Nothing compared: no open issue or feature in progress names a file in this repository.",
            COUNTS.format(0, 0, 0, 0),
        ])
        self.assertNotIn("No overlap", out)

    def test_issue_reads_the_current_body(self):
        self.issue(5, "`scripts/a.py:10-20`")
        self.issue(6, "`scripts/a.py:15`")
        self.issue(7, "`scripts/b.py`")
        code, out, _ = self.recheck("--issue", "5")
        self.assertEqual(code, 0)
        self.assertEqual(out.splitlines(), [
            "Warning: #5 and #6 change the same lines in `scripts/a.py` (10-20 and 15): "
            "don't work on both at once",
            COUNTS.format(2, 0, 0, 0),
        ])

    def test_issue_number_may_have_a_hash(self):
        self.issue(5, "`scripts/a.py`")
        self.issue(6, "`scripts/a.py`")
        code, out, _ = self.recheck("--issue", "#5")
        self.assertEqual(code, 0)
        self.assertIn("Warning: #5 and #6", out)

    def test_exactly_one_of_feature_and_issue_is_required(self):
        for args in ((), ("--feature", FEATURE, "--issue", "5")):
            with self.subTest(args=args):
                code, out, err = self.recheck(*args)
                self.assertEqual(code, 1)
                self.assertEqual(out, "")
                self.assertIn("Error:", err)

    def test_missing_feature_folder_and_closed_issue_are_usage_errors(self):
        self.issue(5, "x", state="closed")
        for args in (("--feature", "specs/999-none"), ("--issue", "5"), ("--issue", "99")):
            with self.subTest(args=args):
                code, out, _ = self.recheck(*args)
                self.assertEqual(code, 1)
                self.assertNotIn("No overlap", out)

    def test_recheck_that_cannot_read_exits_2_and_never_says_no_overlap(self):
        self.issue(5, "`scripts/a.py`")
        cases = {
            "logged out": lambda: setattr(self.fake, "unauthenticated", True),
            "open items": lambda: setattr(self.fake, "fail_on",
                                          lambda a: "issues?state=open" in " ".join(a)),
        }
        for name, break_it in cases.items():
            for args in (("--feature", FEATURE), ("--issue", "5")):
                with self.subTest(name=name, args=args):
                    self.fake.unauthenticated, self.fake.fail_on = False, None
                    break_it()
                    code, out, err = self.recheck(*args)
                    self.assertEqual(code, 2)
                    self.assertTrue(out.startswith("Blast radius recheck could not run: "), out)
                    self.assertNotIn("No overlap", out + err)
                    self.assertNotIn("Compared", out)

    def test_any_other_failure_is_also_could_not_run_with_exit_2(self):
        self.issue(5, "`scripts/a.py`")
        self.issue(8, phase_body(), title="Phase 1: x")
        self.fake.linked_branches[8] = ["phase-branch"]
        original = self.fake._dispatch

        def broken(args):
            if args[:2] == ["api", "graphql"]:
                return self.fake._result(0, stdout="{}", check=False, args=tuple(args))
            return original(args)

        for args in (("--feature", FEATURE), ("--issue", "5")):
            with self.subTest(args=args), patch.object(self.fake, "_dispatch", broken):
                code, out, err = self.recheck(*args)
                self.assertEqual(code, 2, err)
                self.assertTrue(out.startswith("Blast radius recheck could not run: "), out)
                self.assertNotIn("No overlap", out + err)
                self.assertNotIn("Compared", out)
                self.assertIn("something went wrong:", out)
                self.assertNotIn("something went wrong:", err)

    def test_a_failure_to_read_the_named_issue_itself_is_could_not_run(self):
        self.issue(5, "`scripts/a.py`")
        self.fake.fail_on = lambda a: a[:1] == ("api",) and a[-1].endswith("/issues/5")
        code, out, err = self.recheck("--issue", "5")
        self.assertEqual(code, 2, err)
        self.assertTrue(out.startswith("Blast radius recheck could not run: "), out)
        self.assertNotIn("No overlap", out + err)

    def test_a_phase_issue_is_pointed_to_feature(self):
        self.issue(8, phase_body(), title="Phase 1: x")
        code, out, err = self.recheck("--issue", "8")
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertIn("--feature <feature dir>", err)

    def test_a_broken_blast_radius_section_does_not_stop_the_recheck(self):
        (self.root / "project-context.toml").write_text("[blast_radius]\nroutes = 5\n", encoding="utf-8")
        self.issue(1, "`scripts/b.py`")
        for args in (("--feature", FEATURE), ("--issue", "1")):
            with self.subTest(args=args):
                code, out, err = self.recheck(*args)
                self.assertEqual(code, 0, err)

    def test_a_feature_directory_outside_the_repository_is_a_usage_error(self):
        for value in ("specs/../..", "specs/..", "specs/a/b"):
            with self.subTest(value=value):
                code, out, err = self.recheck("--feature", value)
                self.assertEqual(code, 1)
                self.assertEqual(out, "")
                self.assertIn("Error:", err)

    def test_a_feature_directory_that_links_outside_the_repository_is_a_usage_error(self):
        outside = tempfile.TemporaryDirectory()
        self.addCleanup(outside.cleanup)
        link = self.root / "specs" / "901-link"
        try:
            link.symlink_to(outside.name, target_is_directory=True)
        except OSError:
            self.skipTest("symbolic links are not available")
        code, out, err = self.recheck("--feature", "specs/901-link")
        self.assertEqual(code, 1)
        self.assertEqual(out, "")

    def test_a_feature_file_that_links_outside_the_repository_is_a_usage_error(self):
        outside = tempfile.TemporaryDirectory()
        self.addCleanup(outside.cleanup)
        target = Path(outside.name) / "tasks.md"
        target.write_text("`scripts/a.py`\n", encoding="utf-8")
        link = self.root / FEATURE / "tasks.md"
        link.unlink()
        try:
            link.symlink_to(target)
        except OSError:
            self.skipTest("symbolic links are not available")
        code, out, err = self.recheck("--feature", FEATURE)
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertIn("Error:", err)

    def test_a_bad_feature_is_exit_1_even_when_gh_is_logged_out(self):
        self.fake.unauthenticated = True
        for value in ("specs/999-none", "specs/../.."):
            with self.subTest(value=value):
                code, out, err = self.recheck("--feature", value)
                self.assertEqual(code, 1, err)
                self.assertEqual(out, "")
        self.assertEqual(self.fake.calls, [])

    def test_recheck_never_writes(self):
        self.issue(1, "`scripts/a.py`")
        self.recheck("--feature", FEATURE)
        self.recheck("--issue", "1")
        self.assertEqual(self.fake.mutations(), [])


if __name__ == "__main__":
    unittest.main()
