import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))


SCRIPT = Path(__file__).with_name("project_context.py")
VALID = """\
[project]
name = "Example"

[github_project]
owner = "example-org"
number = 123

[review]
required_approvals = 1
"""
NO_REVIEW = VALID.split("\n[review]")[0] + "\n"
MISSING_REVIEW_MESSAGE = (
    "add `[review] required_approvals = N`, using the number of independent approvals your "
    "constitution's Git workflow principle sets (0 for a solo project)"
)


class ProjectContextTest(unittest.TestCase):
    def run_with_config(self, content, *args):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "context.toml"
            path.write_text(content, encoding="utf-8")
            return subprocess.run(
                [sys.executable, str(SCRIPT), "--config", str(path), *args],
                capture_output=True,
                text=True,
                check=False,
            )

    def test_valid_config_is_returned_as_json(self):
        result = self.run_with_config(VALID)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            json.loads(result.stdout),
            {
                "project": {"name": "Example"},
                "github_project": {"owner": "example-org", "number": 123},
                "review": {"required_approvals": 1},
            },
        )

    def parse_with(self, key, value):
        import project_context

        text = VALID.replace(f'{key} = "Example"', f"{key} = {json.dumps(value)}")
        return project_context.parse_context(text)

    def test_description_is_optional_ignored_and_not_validated(self):
        import project_context

        for label, value in (("over-long", "a" * 351), ("multi-line", "a\nb"),
                             ("control character", "a\x1bb"), ("empty", ""), ("not a string", 5)):
            with self.subTest(label=label):
                text = VALID.replace('name = "Example"\n',
                                     f'name = "Example"\ndescription = {json.dumps(value)}\n')
                self.assertEqual({"name": "Example"}, project_context.parse_context(text)["project"])

    def test_a_file_without_a_description_validates(self):
        result = self.run_with_config(VALID)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("description", json.loads(result.stdout)["project"])

    def test_name_is_still_required(self):
        result = self.run_with_config(VALID.replace('name = "Example"\n', 'description = "x"\n'))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("project.name", result.stderr)

    def test_name_and_description_reject_control_and_line_separator_characters(self):
        for key in ("name",):
            for label, char in (("newline", "\n"), ("tab", "\t"), ("escape", "\x1b"),
                                ("DEL", "\x7f"), ("C1 NEL", "\x85"),
                                ("line separator", "\u2028"), ("paragraph separator", "\u2029")):
                with self.subTest(key=key, character=label):
                    with self.assertRaises(ValueError) as raised:
                        self.parse_with(key, f"a{char}b")
                    self.assertEqual(
                        f"project.{key} must be a non-empty single-line string "
                        "without control characters", str(raised.exception))

    def test_name_and_description_reject_bidi_controls(self):
        for key in ("name",):
            for char in ("\U0000202a", "\U0000202e", "\U00002066", "\U00002069",
                         "\U0000200e", "\U0000200f", "\U0000061c"):
                with self.subTest(key=key, character=f"U+{ord(char):04X}"):
                    with self.assertRaises(ValueError) as raised:
                        self.parse_with(key, f"a{char}b")
                    self.assertEqual(
                        f"project.{key} must be a non-empty single-line string "
                        "without control characters", str(raised.exception))

    def test_name_and_description_reject_every_other_format_character(self):
        # Unicode category Cf, except ZWJ, ZWNJ and soft hyphen: zero-width space, word joiner,
        # byte order mark, a tag character, invisible operators.
        import project_context

        for key in ("name",):
            for code in (0x200B, 0x2060, 0xFEFF, 0xE0041, 0xE0001, 0x2061, 0x180E):
                with self.subTest(key=key, character=f"U+{code:04X}"):
                    default = "Example"
                    text = VALID.replace(f'{key} = "{default}"', f'{key} = "a\\U{code:08x}b"')
                    with self.assertRaises(ValueError) as raised:
                        project_context.parse_context(text)
                    self.assertEqual(
                        f"project.{key} must be a non-empty single-line string "
                        "without control characters", str(raised.exception))

    def test_name_and_description_keep_a_joiner_sequence_and_a_zero_width_non_joiner(self):
        import project_context

        for key in ("name",):
            text = "a" + chr(0x200C) + "b \U0001f468" + chr(0x200D) + "\U0001f469" + chr(0x200D) + "\U0001f467"
            default = "Example"
            parsed = project_context.parse_context(
                VALID.replace(f'{key} = "{default}"', f'{key} = "{text}"'))
            self.assertEqual(text, parsed["project"][key])

    def test_name_and_description_keep_zero_width_joiner_and_soft_hyphen(self):
        for key in ("name",):
            for text in ("\U0001f468\U0000200d\U0001f469", "co\U000000adoperate"):
                with self.subTest(key=key, text=text):
                    import project_context

                    default = "Example"
                    parsed = project_context.parse_context(
                        VALID.replace(f'{key} = "{default}"', f'{key} = "{text}"'))
                    self.assertEqual(text, parsed["project"][key])

    def test_name_and_description_keep_ordinary_non_ascii_text(self):
        text = "Käyttäjä — ü 日本"
        for key in ("name",):
            with self.subTest(key=key):
                self.assertEqual(text, self.parse_with(key, text)["project"][key])

    def test_missing_and_invalid_values_fail_explicitly(self):
        for invalid, expected in (
            (VALID.replace('name = "Example"\n', ""), "project.name"),
            (VALID.replace('owner = "example-org"', 'owner = ""'), "github_project.owner"),
            (VALID.replace('owner = "example-org"', 'owner = "-bad"'), "github_project.owner"),
            (VALID.replace("number = 123", "number = 0"), "github_project.number"),
            (VALID.replace("number = 123", "number = true"), "github_project.number"),
            (VALID + "\nunexpected = 1\n", "unexpected"),
            ("[project\n", "TOML"),
        ):
            with self.subTest(expected=expected, content=invalid):
                result = self.run_with_config(invalid)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(expected, result.stderr)
                self.assertEqual(result.stdout, "")

    def test_missing_config_fails_explicitly(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "missing.toml"
            result = subprocess.run(
                [sys.executable, str(SCRIPT), "--config", str(path)],
                capture_output=True,
                text=True,
                check=False,
            )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("missing.toml", result.stderr)
        self.assertIn("run `python3 scripts/bootstrap.py init`", result.stderr)
        self.assertEqual(result.stdout, "")

    def test_default_config_is_found_outside_the_repository(self):
        # The default path is resolved from the script's location, not the working directory.
        with tempfile.TemporaryDirectory() as repository, tempfile.TemporaryDirectory() as elsewhere:
            scripts = Path(repository) / "scripts"
            scripts.mkdir()
            script = scripts / SCRIPT.name
            script.write_text(SCRIPT.read_text(encoding="utf-8"), encoding="utf-8")
            # The leaf modules the script imports from its own directory.
            for name in ("display_text.py", "path_globs.py"):
                sibling = SCRIPT.with_name(name)
                (scripts / name).write_text(sibling.read_text(encoding="utf-8"), encoding="utf-8")
            (Path(repository) / "project-context.toml").write_text(VALID, encoding="utf-8")
            result = subprocess.run(
                [sys.executable, str(script)],
                cwd=elsewhere,
                capture_output=True,
                text=True,
                check=False,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["github_project"]["number"], 123)

    def test_example_config_is_valid(self):
        example = SCRIPT.parent.parent / "project-context.example.toml"
        result = subprocess.run(
            [sys.executable, str(SCRIPT), "--config", str(example)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_project_owner_must_match_repository_owner_for_scoped_tokens(self):
        matching = self.run_with_config(VALID, "--repository-owner", "EXAMPLE-ORG")
        self.assertEqual(matching.returncode, 0, matching.stderr)

        mismatched = self.run_with_config(VALID, "--repository-owner", "another-org")
        self.assertNotEqual(mismatched.returncode, 0)
        self.assertIn("cross-owner Projects are not supported", mismatched.stderr)

    def test_the_retired_toolkit_section_is_rejected(self):
        result = self.run_with_config(VALID + "\n[toolkit]\nexport_source = true\n")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("unknown sections: toolkit", result.stderr)

    def test_the_retired_toolkit_export_source_flag_is_rejected(self):
        result = self.run_with_config(VALID, "--toolkit-export-source")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("unrecognized arguments: --toolkit-export-source", result.stderr)

    def test_example_config_has_no_toolkit_section(self):
        example = SCRIPT.parent.parent / "project-context.example.toml"
        self.assertNotIn("toolkit", example.read_text(encoding="utf-8"))

    def test_unknown_or_missing_sections_are_named(self):
        misspelled = self.run_with_config(NO_REVIEW + "\n[reveiw]\nrequired_approvals = 1\n")
        self.assertNotEqual(misspelled.returncode, 0)
        self.assertIn("unknown sections: reveiw", misspelled.stderr)
        self.assertIn("required sections: project, github_project, review", misspelled.stderr)

        missing = self.run_with_config('[project]\nname = "Example"\n')
        self.assertNotEqual(missing.returncode, 0)
        self.assertIn("missing sections: github_project", missing.stderr)
        self.assertIn("required sections: project, github_project, review", missing.stderr)


class ReviewSettingTest(unittest.TestCase):
    def run_with_config(self, content, *args):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "context.toml"
            path.write_text(content, encoding="utf-8")
            return subprocess.run(
                [sys.executable, str(SCRIPT), "--config", str(path), *args],
                capture_output=True,
                text=True,
                check=False,
            )

    def test_explicit_zero_and_one_are_accepted(self):
        for count in (0, 1):
            with self.subTest(count=count):
                result = self.run_with_config(NO_REVIEW + f"\n[review]\nrequired_approvals = {count}\n")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(json.loads(result.stdout)["review"], {"required_approvals": count})

    def test_missing_review_section_is_an_error(self):
        result = self.run_with_config(NO_REVIEW)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(MISSING_REVIEW_MESSAGE, result.stderr)
        self.assertEqual(result.stdout, "")

    def test_missing_required_approvals_key_is_an_error(self):
        result = self.run_with_config(NO_REVIEW + "\n[review]\n")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(MISSING_REVIEW_MESSAGE, result.stderr)
        self.assertEqual(result.stdout, "")

    def test_required_approvals_flag_prints_the_explicit_value(self):
        for expected in ("0", "1", "2"):
            with self.subTest(expected=expected):
                result = self.run_with_config(
                    NO_REVIEW + f"\n[review]\nrequired_approvals = {expected}\n", "--required-approvals"
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout.strip(), expected)

        result = self.run_with_config(NO_REVIEW, "--required-approvals")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "")

    def test_help_and_example_warn_that_a_team_needs_one_or_more(self):
        sentence = "A team project must set at least 1; 0 lets any member merge their own pull request without review."
        example = (SCRIPT.parent.parent / "project-context.example.toml").read_text(encoding="utf-8")
        self.assertIn(" ".join(sentence.split()), " ".join(example.replace("# ", "").split()))
        helped = subprocess.run(
            [sys.executable, str(SCRIPT.with_name("bootstrap.py")), "init", "--help"],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(helped.returncode, 0, helped.stderr)
        self.assertIn(" ".join(sentence.split()), " ".join(helped.stdout.split()))

    def test_example_config_states_zero_and_points_to_the_constitution(self):
        text = (SCRIPT.parent.parent / "project-context.example.toml").read_text(encoding="utf-8")
        self.assertIn("required_approvals = 0", text)
        self.assertIn("constitution", text)
        self.assertNotIn("# required_approvals", text)

    def test_invalid_review_settings_are_rejected(self):
        for invalid, expected in (
            (NO_REVIEW + "\n[review]\nrequired_approvals = true\n", "review.required_approvals"),
            (NO_REVIEW + "\n[review]\nrequired_approvals = -1\n", "review.required_approvals"),
            (NO_REVIEW + '\n[review]\nrequired_approvals = "1"\n', "review.required_approvals"),
            (NO_REVIEW + "\n[review]\nrequired_approvals = 1.5\n", "review.required_approvals"),
            (NO_REVIEW + "\n[review]\nrequired_reviewers = 1\n", "review keys"),
            (NO_REVIEW + "\nreview = 1\n", "review"),
        ):
            with self.subTest(content=invalid):
                result = self.run_with_config(invalid)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(expected, result.stderr)
                self.assertEqual(result.stdout, "")

    def test_example_config_documents_the_review_setting(self):
        example = SCRIPT.parent.parent / "project-context.example.toml"
        self.assertIn("required_approvals", example.read_text(encoding="utf-8"))


class ExclusiveFlagsTest(unittest.TestCase):
    def test_mode_flags_cannot_be_combined(self):
        for flags in (
            ("--bootstrap-state", "--required-approvals"),
            ("--bootstrap-state", "--board-owner-or-skip"),
        ):
            with self.subTest(flags=flags):
                result = subprocess.run(
                    [sys.executable, str(SCRIPT), *flags],
                    capture_output=True, text=True, check=False,
                )
                self.assertEqual(result.returncode, 2)
                self.assertIn("not allowed with", result.stderr)

    def test_repository_owner_error_does_not_claim_scoped_tokens(self):
        import project_context

        with self.assertRaises(ValueError) as raised:
            project_context.validate_repository_owner(
                {"github_project": {"owner": "a"}}, "b"
            )
        self.assertNotIn("scoped", str(raised.exception))
        self.assertIn("must match the repository owner", str(raised.exception))


class BootstrapStateTest(unittest.TestCase):
    def state(self, *paths):
        """Create the given files (or directories, with a trailing slash) and ask for the state."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "scripts").mkdir()
            (root / "scripts" / "project_context.py").write_text("", encoding="utf-8")
            for name in paths:
                target = root / name
                if name.endswith("/"):
                    target.mkdir(parents=True)
                else:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text("", encoding="utf-8")
            return subprocess.run(
                [sys.executable, str(SCRIPT), "--bootstrap-state", "--root", str(root)],
                capture_output=True,
                text=True,
                check=False,
            )

    def assert_state(self, expected, *paths):
        result = self.state(*paths)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, expected + "\n", paths)

    def test_a_repository_without_bootstrap_artifacts_is_uninitialized(self):
        self.assert_state("uninitialized")
        self.assert_state("uninitialized", "specs/")
        self.assert_state("uninitialized", "specs/.gitkeep", "README.md")

    def test_any_bootstrap_artifact_makes_it_initialized(self):
        # A half-initialized repository is initialized, so a deleted file cannot silence the checks.
        self.assert_state("initialized", "ROADMAP.md")
        self.assert_state("initialized", "project-context.toml")
        self.assert_state("initialized", ".specify/memory/constitution.md")
        self.assert_state("initialized", "specs/001-x/")
        self.assert_state("initialized", "specs/001-x/", "project-context.toml")

    def test_a_wrong_root_is_an_error_not_uninitialized(self):
        with tempfile.TemporaryDirectory() as directory:
            for root in (Path(directory) / "typo", Path(directory)):
                with self.subTest(root=root):
                    result = subprocess.run(
                        [sys.executable, str(SCRIPT), "--bootstrap-state", "--root", str(root)],
                        capture_output=True,
                        text=True,
                        check=False,
                    )
                    self.assertEqual(result.returncode, 1)
                    self.assertEqual(result.stdout, "")
                    self.assertIn("not a repository root", result.stderr)
                    self.assertIn(str(root), result.stderr)

    def test_messages_use_no_slash_style_skill_names(self):
        import project_context

        for message in (project_context.NOT_INITIALIZED_MESSAGE, project_context.ROADMAP_MISSING_HINT):
            self.assertNotIn("/roadmap-write", message)
        self.assertIn("`roadmap-write` skill", project_context.ROADMAP_MISSING_HINT)

    def test_the_helper_names_the_missing_file_and_bootstrap_guide(self):
        import project_context

        self.assertIn("docs/bootstrap.md", project_context.NOT_INITIALIZED_MESSAGE)
        self.assertIn("ROADMAP.md", project_context.NOT_INITIALIZED_MESSAGE)


class BoardOwnerOrSkipTest(unittest.TestCase):
    """`--board-owner-or-skip`: the owner on stdout; notices and errors for the workflow on stderr."""

    def run_mode(self, *, files=(), app="false", pat="false", owner="example-org", config=None):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "scripts").mkdir()
            (root / "scripts" / "project_context.py").write_text("", encoding="utf-8")
            for name in files:
                (root / name).write_text("", encoding="utf-8")
            if config is not None:
                (root / "project-context.toml").write_text(config, encoding="utf-8")
            return subprocess.run(
                [
                    sys.executable, str(SCRIPT), "--board-owner-or-skip",
                    "--root", str(root), "--config", str(root / "project-context.toml"),
                    "--repository-owner", owner,
                ],
                capture_output=True,
                text=True,
                check=False,
                env={"PATH": "/usr/bin:/bin", "HAS_BOARD_APP": app, "HAS_BOARD_PAT": pat},
            )

    def test_without_a_credential_it_names_both_options_and_prints_no_owner(self):
        for files, config in ((), None), (("ROADMAP.md",), VALID):
            with self.subTest(files=files):
                result = self.run_mode(files=files, config=config)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout, "")
                self.assertIn("::notice::Board sync skipped", result.stderr)
                self.assertIn("PROJECT_STATUS_APP_ID", result.stderr)
                self.assertIn("PROJECT_BOARD_TOKEN", result.stderr)

    def test_before_bootstrap_it_skips_with_a_notice(self):
        result = self.run_mode(app="true")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertIn("::notice::Board sync skipped", result.stderr)
        self.assertIn("project-context.toml", result.stderr)
        self.assertIn("docs/bootstrap.md", result.stderr)
        self.assertNotIn("Board sync uses", result.stderr)

    def test_once_initialized_a_missing_file_is_an_error(self):
        result = self.run_mode(app="true", files=("ROADMAP.md",))
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, "")
        self.assertIn("::error::Missing project context", result.stderr)
        self.assertIn("python3 scripts/bootstrap.py init", result.stderr)

    def test_once_initialized_a_missing_review_section_is_an_error(self):
        result = self.run_mode(app="true", files=("ROADMAP.md",), config=NO_REVIEW)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, "")
        self.assertTrue(result.stderr.startswith("::error::"), result.stderr)
        self.assertIn(MISSING_REVIEW_MESSAGE, result.stderr)

    def test_it_prints_the_owner_and_names_the_credential_in_use(self):
        for app, pat, used, other in (
            ("true", "false", "the GitHub App", "PROJECT_BOARD_TOKEN"),
            ("false", "true", "PROJECT_BOARD_TOKEN", "GitHub App"),
            ("true", "true", "the GitHub App", "PROJECT_BOARD_TOKEN"),
        ):
            with self.subTest(app=app, pat=pat):
                result = self.run_mode(app=app, pat=pat, config=VALID)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout, "example-org\n")
                self.assertIn(f"::notice::Board sync uses {used}", result.stderr)
                self.assertNotIn(other, result.stderr)

    def test_an_owner_other_than_the_repository_owner_fails(self):
        result = self.run_mode(app="true", config=VALID, owner="another-org")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, "")
        self.assertIn("must match the repository owner", result.stderr)

    def test_an_invalid_file_fails(self):
        result = self.run_mode(app="true", config="[project\n")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, "")
        self.assertIn("TOML", result.stderr)
        self.assertTrue(result.stderr.startswith("::error::"), result.stderr)

    def test_an_owner_mismatch_is_an_error_annotation_and_not_a_toml_error(self):
        result = self.run_mode(app="true", config=VALID, owner="another-org")
        self.assertTrue(result.stderr.startswith("::error::github_project.owner"), result.stderr)
        self.assertNotIn("TOML", result.stderr)

    def test_the_repository_owner_is_required(self):
        result = subprocess.run(
            [sys.executable, str(SCRIPT), "--board-owner-or-skip"],
            capture_output=True, text=True, check=False,
            env={"PATH": "/usr/bin:/bin", "HAS_BOARD_APP": "true"},
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn("--repository-owner", result.stderr)

    def test_the_mode_cannot_be_combined_with_the_others(self):
        result = subprocess.run(
            [sys.executable, str(SCRIPT), "--board-owner-or-skip", "--required-approvals"],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(result.returncode, 2)


class ParseContextTest(unittest.TestCase):
    def setUp(self):
        import project_context

        self.module = project_context

    def test_valid_text_returns_the_context(self):
        self.assertEqual(
            self.module.parse_context(VALID),
            {
                "project": {"name": "Example"},
                "github_project": {"owner": "example-org", "number": 123},
                "review": {"required_approvals": 1},
            },
        )

    def test_missing_review_uses_the_missing_review_message(self):
        with self.assertRaises(ValueError) as raised:
            self.module.parse_context(NO_REVIEW)
        self.assertEqual(str(raised.exception), self.module.MISSING_REVIEW_MESSAGE)

    def test_invalid_values_raise_value_error(self):
        for invalid, expected in (
            (VALID.replace("number = 123", "number = 0"), "github_project.number"),
            (VALID.replace("required_approvals = 1", "required_approvals = -1"), "required_approvals"),
            (VALID + "\n[extra]\nx = 1\n", "unknown sections: extra"),
        ):
            with self.subTest(expected=expected):
                with self.assertRaisesRegex(ValueError, expected):
                    self.module.parse_context(invalid)

    def test_invalid_toml_raises_decode_error(self):
        import tomllib

        with self.assertRaises(tomllib.TOMLDecodeError):
            self.module.parse_context("not = [valid")

    def test_load_context_matches_parse_context(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "context.toml"
            path.write_text(VALID, encoding="utf-8")
            self.assertEqual(self.module.load_context(path), self.module.parse_context(VALID))
            path.write_text(NO_REVIEW, encoding="utf-8")
            with self.assertRaises(ValueError) as raised:
                self.module.load_context(path)
            self.assertEqual(str(raised.exception), self.module.MISSING_REVIEW_MESSAGE)

    def test_load_context_rejects_a_bare_carriage_return_between_keys(self):
        import tomllib

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "context.toml"
            path.write_bytes(b"a = 1\rb = 2\n")
            with self.assertRaises(tomllib.TOMLDecodeError):
                self.module.load_context(path)


FAILURE = """
[[blast_radius.irreversible_failures]]
name = "data-loss"
outcome = "a migration deletes records"
paths = ["migrations/**"]
"""


class BlastRadiusSectionTest(unittest.TestCase):
    def setUp(self):
        import project_context

        self.module = project_context

    def rejected(self, extra, expected):
        with self.assertRaises(ValueError) as raised:
            self.module.parse_context(VALID + extra)
        self.assertIn(expected, str(raised.exception))

    def test_the_section_is_optional(self):
        self.assertNotIn("blast_radius", self.module.parse_context(VALID))

    def test_every_existing_required_section_message_is_unchanged(self):
        with self.assertRaises(ValueError) as raised:
            self.module.parse_context(NO_REVIEW + "\n[blast_radius.routes]\ndocs = 'default'\n")
        self.assertEqual(str(raised.exception), self.module.MISSING_REVIEW_MESSAGE)
        with self.assertRaisesRegex(ValueError, "unknown sections: extra"):
            self.module.parse_context(VALID + "\n[blast_radius.routes]\n[extra]\nx = 1\n")

    def test_empty_routes_and_an_empty_failure_list_are_valid(self):
        for extra in ("\n[blast_radius]\n", "\n[blast_radius.routes]\n", "\n[blast_radius]\nirreversible_failures = []\n"):
            with self.subTest(extra=extra):
                self.assertIn("blast_radius", self.module.parse_context(VALID + extra))

    def test_a_valid_section_is_returned(self):
        context = self.module.parse_context(
            VALID + "\n[blast_radius.routes]\ndocs = 'default'\ngithub-write = 'critical-review'\n" + FAILURE
        )
        self.assertEqual(
            context["blast_radius"],
            {
                "routes": {"docs": "default", "github-write": "critical-review"},
                "irreversible_failures": [
                    {
                        "name": "data-loss",
                        "outcome": "a migration deletes records",
                        "paths": ["migrations/**"],
                    }
                ],
            },
        )

    def test_unknown_keys_are_named(self):
        self.rejected("\n[blast_radius]\nrotes = {}\n", "blast_radius.rotes")
        self.rejected(FAILURE + "severity = 'high'\n", "blast_radius.irreversible_failures[0].severity")

    def test_route_names_and_values(self):
        for name in ("Docs", "a_b", "-a", "a--b", "a-"):
            with self.subTest(name=name):
                self.rejected(
                    f'\n[blast_radius.routes]\n"{name}" = "default"\n',
                    f"blast_radius.routes: route name '{name}' must be lowercase words joined by hyphens",
                )
        for value in ('""', "'  '", "3"):
            with self.subTest(value=value):
                self.rejected(
                    f"\n[blast_radius.routes]\ndocs = {value}\n",
                    "blast_radius.routes.docs must be a non-empty profile name",
                )

    def test_shapes_must_be_tables_and_lists(self):
        self.rejected("\n[blast_radius]\nroutes = 'x'\n", "blast_radius.routes must be a table")
        self.rejected("\n[blast_radius]\nirreversible_failures = 'x'\n", "blast_radius.irreversible_failures must be")
        self.rejected("\n[blast_radius]\nirreversible_failures = [1]\n", "blast_radius.irreversible_failures[0] must be a table")

    def test_at_most_five_failures(self):
        five = "".join(FAILURE.replace("data-loss", f"f{i}") for i in range(5))
        self.assertIn("blast_radius", self.module.parse_context(VALID + five))
        six = five + FAILURE.replace("data-loss", "f5")
        self.rejected(six, "blast_radius.irreversible_failures: at most 5 entries")

    def test_failure_names(self):
        self.rejected(FAILURE.replace("data-loss", "Data_Loss"), "blast_radius.irreversible_failures[0].name must be lowercase words joined by hyphens")
        self.rejected(FAILURE + FAILURE, "blast_radius.irreversible_failures[1].name")
        self.rejected(FAILURE.replace('name = "data-loss"\n', ""), "blast_radius.irreversible_failures[0].name is missing")

    def test_failure_outcomes(self):
        for value in ('""', '"two\\nlines"', "3"):
            with self.subTest(value=value):
                self.rejected(
                    FAILURE.replace('"a migration deletes records"', value),
                    "blast_radius.irreversible_failures[0].outcome must be a non-empty single line",
                )
        self.rejected(FAILURE.replace('outcome = "a migration deletes records"\n', ""), "blast_radius.irreversible_failures[0].outcome is missing")

    def test_failure_paths(self):
        for value in ("[]", "'x'", "[1]", '[""]'):
            with self.subTest(value=value):
                self.rejected(
                    FAILURE.replace('["migrations/**"]', value),
                    "blast_radius.irreversible_failures[0].paths must be a non-empty list of path patterns",
                )
        self.rejected(FAILURE.replace('paths = ["migrations/**"]\n', ""), "blast_radius.irreversible_failures[0].paths is missing")

    def test_route_profiles_and_paths_reject_control_characters(self):
        self.rejected('\n[blast_radius.routes]\ndocs = "a\\u0001b"\n',
                      "blast_radius.routes.docs must be a non-empty profile name")
        self.rejected(FAILURE.replace('["migrations/**"]', '["a\\u0007b"]'),
                      "blast_radius.irreversible_failures[0].paths must be relative")

    def test_paths_must_be_relative_without_dot_dot(self):
        for value in ('"/etc/**"', '"../x"', '"a/../b"', '"C:/x"', '"\\\\share"'):
            with self.subTest(value=value):
                self.rejected(FAILURE.replace('["migrations/**"]', f"[{value}]"),
                              "blast_radius.irreversible_failures[0].paths must be relative")
        self.assertIn("blast_radius", self.module.parse_context(
            VALID + FAILURE.replace('["migrations/**"]', '["a..b/**", "x"]')))
        # was '["a..b/**", "./x"]': a "./" segment is now rejected (test_paths_must_be_plain_...)

    def test_paths_must_be_plain_without_dot_empty_segments_backslash_or_edge_whitespace(self):
        message = ('blast_radius.irreversible_failures[0].paths: "{}" must not have an empty or "." '
                   'segment, a trailing "/", a backslash, or leading or trailing whitespace')
        for pattern, value in (("./x", '"./x"'), ("a/./b", '"a/./b"'), ("a//b", '"a//b"'),
                               ("migrations/", '"migrations/"'), ("a\\b", '"a\\\\b"'),
                               (" x", '" x"'), ("x ", '"x "'), (".", '"."'), ("a/.", '"a/."')):
            with self.subTest(pattern=pattern):
                self.rejected(FAILURE.replace('["migrations/**"]', f"[{value}]"),
                              message.format(pattern))
        for value in ('"a b/**"', '"a..b"', '".github/**"', '"a/.hidden"', '"*.md"'):
            with self.subTest(accepted=value):
                self.assertIn("blast_radius", self.module.parse_context(
                    VALID + FAILURE.replace('["migrations/**"]', f"[{value}]")))

    def test_outcomes_must_not_contain_angle_brackets_or_at(self):
        for char in "<>@":
            outcome = f"a migration {char} deletes records"
            with self.subTest(char=char):
                self.rejected(FAILURE.replace("a migration deletes records", outcome),
                              f'blast_radius.irreversible_failures[0].outcome: "{outcome}" must '
                              "not contain <, > or @")
        self.assertIn("blast_radius", self.module.parse_context(
            VALID + FAILURE.replace("deletes records", "deletes records (all of them) & more")))

    def test_paths_must_be_valid_globs(self):
        for value, reason in (('"a[b"', "unterminated"), ('"a[z-a]"', "invalid range")):
            # was also "migrations/" and "a//b" with "empty path segment": the plain-path rule
            # now rejects them first, with its own message
            with self.subTest(value=value):
                pattern = value.strip('"')
                self.rejected(
                    FAILURE.replace('["migrations/**"]', f"[{value}]"),
                    f"blast_radius.irreversible_failures[0].paths: invalid pattern '{pattern}': {reason}",
                )

    def test_a_route_may_be_a_table_with_a_profile_and_paths(self):
        for routes in ('docs = "default"\ncode = { profile = "implementation", paths = ["scripts/**", "*.md"] }',
                       'code = { profile = "implementation" }',
                       'code = { profile = "implementation", paths = [] }'):
            with self.subTest(routes=routes):
                context = self.module.parse_context(VALID + f"\n[blast_radius.routes]\n{routes}\n")
                self.assertIn("code" if "code" in routes else "docs", context["blast_radius"]["routes"])

    def test_a_table_route_needs_a_non_empty_profile(self):
        for table in ('{ paths = ["a"] }', '{ profile = "" }', '{ profile = " " }', "{ profile = 5 }",
                      '{ profile = "a\\u0001b" }'):
            with self.subTest(table=table):
                self.rejected(f"\n[blast_radius.routes]\ncode = {table}\n",
                              "blast_radius.routes.code.profile must be a non-empty profile name")

    def test_a_table_route_rejects_other_keys_naming_them(self):
        self.rejected('\n[blast_radius.routes]\ncode = { profile = "default", glob = ["a"] }\n',
                      "blast_radius.routes.code.glob is not a known field")

    def test_a_table_routes_paths_are_a_list_of_strings(self):
        for value in ('"a"', "[1]", '[""]', '[" "]'):
            with self.subTest(value=value):
                self.rejected(f'\n[blast_radius.routes]\ncode = {{ profile = "default", paths = {value} }}\n',
                              "blast_radius.routes.code.paths must be a list of path patterns")

    def test_a_table_routes_paths_are_checked_like_the_failures_paths(self):
        route = '\n[blast_radius.routes]\ncode = {{ profile = "default", paths = [{}] }}\n'
        for value in ('"/etc/**"', '"../x"', '"a\\u0007b"'):
            with self.subTest(value=value):
                self.rejected(route.format(value), "blast_radius.routes.code.paths must be relative")
        for pattern, value in (("./x", '"./x"'), ("migrations/", '"migrations/"'), ("a\\b", '"a\\\\b"'),
                               (" x", '" x"')):
            with self.subTest(pattern=pattern):
                self.rejected(route.format(value),
                              f'blast_radius.routes.code.paths: "{pattern}" must not have an empty or "." '
                              'segment, a trailing "/", a backslash, or leading or trailing whitespace')
        self.rejected(route.format('"a[b"'),
                      "blast_radius.routes.code.paths: invalid pattern 'a[b': unterminated")

    def test_parsing_never_reads_a_file(self):
        # A profile that agents.toml does not define must not matter, and no file is opened.
        from unittest import mock

        with mock.patch("builtins.open", side_effect=AssertionError("opened a file")), \
                mock.patch.object(Path, "read_bytes", side_effect=AssertionError("read a file")), \
                mock.patch.object(Path, "read_text", side_effect=AssertionError("read a file")):
            self.module.parse_context(VALID + "\n[blast_radius.routes]\ndocs = 'no-such-profile'\n")


ROUTES = "\n[blast_radius.routes]\ndocs = 'default'\ncode = 'implementation'\n"
AGENTS = "[profiles.default.claude]\nmodel = 'm'\n\n[profiles.implementation.claude]\nmodel = 'm'\n"


class RouteProfilesCommandTest(unittest.TestCase):
    def run_command(self, content, agents, *args, env=None):
        """Run the command with a temporary repository root; `agents` is the text of
        agent-definitions/agents.toml, or None for no file."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = root / "context.toml"
            config.write_text(content, encoding="utf-8")
            (root / "ROADMAP.md").write_text("# Roadmap\n", encoding="utf-8")  # initialized
            if agents is not None:
                (root / "agent-definitions").mkdir()
                (root / "agent-definitions" / "agents.toml").write_text(agents, encoding="utf-8")
            return subprocess.run(
                [sys.executable, str(SCRIPT), "--config", str(config), "--root", str(root), *args],
                capture_output=True,
                text=True,
                check=False,
                env=env,
            )

    def message(self, extra):
        """The one stderr line of a rejected section, after the file's name."""
        result = self.run_command(VALID + extra, AGENTS)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, "")
        lines = result.stderr.splitlines()
        self.assertEqual(len(lines), 1, result.stderr)
        self.assertNotIn("\x1b", result.stderr)
        return lines[0].split(": ", 1)[1]

    def test_a_bad_route_name_is_printed_escaped_on_one_line_and_cut(self):
        for name, shown in (
            ("a\\nb", "'a\\nb'"),  # a line feed, shown as the two characters backslash and n
            ("a\\u001bb", "'a\\x1bb'"),  # an ESC character
            ("A" * 100, "'" + "A" * 76 + "..."),  # more than 80 characters
        ):
            with self.subTest(name=name):
                self.assertEqual(
                    self.message(f'\n[blast_radius.routes]\n"{name}" = "default"\n'),
                    f"blast_radius.routes: route name {shown} must be lowercase words joined by hyphens",
                )

    def test_an_unknown_key_is_printed_escaped_on_one_line_and_cut(self):
        for key, shown in (
            ("a\\nb", "a\\nb"),
            ("a\\u001bb", "a\\x1bb"),
            ("k" * 100, "k" * 77 + "..."),
        ):
            with self.subTest(key=key):
                self.assertEqual(
                    self.message(f'\n[blast_radius]\n"{key}" = 1\n'),
                    f"blast_radius.{shown} is not a known setting",
                )

    def test_a_route_with_an_undefined_profile_fails(self):
        result = self.run_command(VALID + ROUTES.replace("'implementation'", "'nope'"), AGENTS)
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            'blast_radius.routes.code: profile "nope" is not defined in '
            "agent-definitions/agents.toml",
            result.stderr,
        )
        self.assertEqual(result.stdout, "")

    def test_a_missing_agents_toml_is_named_and_not_blamed_on_the_context(self):
        result = self.run_command(VALID + ROUTES, None)
        self.assertEqual(result.returncode, 1)
        self.assertIn("agent-definitions/agents.toml not found: it is needed to check the "
                      "[blast_radius] routes.", result.stderr)
        self.assertNotIn("Invalid project context", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_a_broken_agents_toml_is_named_and_not_blamed_on_the_context(self):
        result = self.run_command(VALID + ROUTES, "not = [valid")
        self.assertEqual(result.returncode, 1)
        self.assertIn("agent-definitions/agents.toml is not valid", result.stderr)
        self.assertNotIn("Invalid project context", result.stderr)

    def test_an_unreadable_agents_toml_gives_one_line(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = root / "context.toml"
            config.write_text(VALID + ROUTES, encoding="utf-8")
            (root / "ROADMAP.md").write_text("# Roadmap\n", encoding="utf-8")
            (root / "agent-definitions" / "agents.toml").mkdir(parents=True)  # a folder, not a file
            result = subprocess.run(
                [sys.executable, str(SCRIPT), "--config", str(config), "--root", str(root)],
                capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 1)
        self.assertIn("cannot read agent-definitions/agents.toml", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_defined_profiles_pass(self):
        result = self.run_command(VALID + ROUTES, AGENTS)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["blast_radius"]["routes"]["code"], "implementation")

    def test_without_routes_agents_toml_is_not_read(self):
        for extra in ("", "\n[blast_radius]\n"):
            with self.subTest(extra=extra):
                self.assertEqual(self.run_command(VALID + extra, None).returncode, 0)

    def test_the_other_modes_never_read_agents_toml(self):
        bad_routes = VALID + ROUTES.replace("'implementation'", "'nope'")
        for agents in (None, "not = [valid"):
            for args, expected in (
                (("--required-approvals",), "1\n"),
                (("--bootstrap-state",), "initialized\n"),
            ):
                with self.subTest(agents=agents, args=args):
                    result = self.run_command(bad_routes, agents, *args)
                    self.assertEqual((result.returncode, result.stdout), (0, expected), result.stderr)
            with self.subTest(agents=agents, args="board"):
                result = self.run_command(
                    bad_routes,
                    agents,
                    "--board-owner-or-skip",
                    "--repository-owner",
                    "example-org",
                    env={"HAS_BOARD_PAT": "true", "PATH": ""},
                )
                self.assertEqual((result.returncode, result.stdout), (0, "example-org\n"), result.stderr)

    def test_helpers_report_the_exact_message(self):
        import project_context

        context = project_context.parse_context(VALID + ROUTES.replace("docs = 'default'", "docs = 'nope'"))
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / "agent-definitions").mkdir()
            (Path(directory) / "agent-definitions" / "agents.toml").write_text(AGENTS, encoding="utf-8")
            self.assertEqual(project_context.profile_names(directory), {"default", "implementation"})
            with self.assertRaises(ValueError) as raised:
                project_context.check_route_profiles(context, directory)
        self.assertEqual(
            str(raised.exception),
            'blast_radius.routes.docs: profile "nope" is not defined in agent-definitions/agents.toml',
        )


class TableRouteProfileTest(unittest.TestCase):
    def check(self, routes, profiles=AGENTS):
        import project_context

        context = project_context.parse_context(VALID + f"\n[blast_radius.routes]\n{routes}\n")
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / "agent-definitions").mkdir()
            (Path(directory) / "agent-definitions" / "agents.toml").write_text(profiles, encoding="utf-8")
            project_context.check_route_profiles(context, directory)

    def test_the_profile_of_a_table_route_is_checked(self):
        self.check('docs = "default"\ncode = { profile = "implementation", paths = ["a"] }')
        with self.assertRaises(ValueError) as raised:
            self.check('code = { profile = "nope", paths = ["a"] }')
        self.assertEqual(
            str(raised.exception),
            'blast_radius.routes.code: profile "nope" is not defined in agent-definitions/agents.toml')



TWO_FAILURES = FAILURE + """
[[blast_radius.irreversible_failures]]
name = "leak"
outcome = "a secret is published"
paths = ["docs/**", "scripts/*.py", "gone/**"]
"""


class UnmatchedPathWarningTest(unittest.TestCase):
    """The plain validation mode warns about a pattern that matches no tracked file (T042)."""

    # No global or system Git configuration: the tests do not depend on the developer's setup.
    HERMETIC_GIT = {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}

    def run_command(self, content, *args, tracked=("migrations/m.sql", "scripts/a.py"),
                    git=True, env=None, agents=None):
        git_env = {**os.environ, **self.HERMETIC_GIT}
        env = git_env if env is None else env
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = root / "context.toml"
            config.write_text(content, encoding="utf-8")
            (root / "ROADMAP.md").write_text("# Roadmap\n", encoding="utf-8")
            if agents:
                (root / "agent-definitions").mkdir()
                (root / "agent-definitions" / "agents.toml").write_text(agents, encoding="utf-8")
            if git:
                subprocess.run(["git", "init", "-q", str(root)], check=True, env=git_env)
                for name in tracked:
                    (root / name).parent.mkdir(parents=True, exist_ok=True)
                    (root / name).write_text("x", encoding="utf-8")
                subprocess.run(["git", "-C", str(root), "add", "-A", "--", *tracked],
                               check=True, env=git_env)
            return subprocess.run(
                [sys.executable, str(SCRIPT), "--config", str(config), "--root", str(root), *args],
                capture_output=True, text=True, check=False, env=env)

    def warning(self, index, pattern):
        return (f'Warning: blast_radius.irreversible_failures[{index}].paths: "{pattern}" '
                "matches no tracked file.\n")

    def test_a_pattern_matching_no_tracked_file_is_warned_about_and_validation_passes(self):
        result = self.run_command(VALID + TWO_FAILURES)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, self.warning(1, "docs/**") + self.warning(1, "gone/**"))
        self.assertIn("blast_radius", json.loads(result.stdout))

    def test_a_route_pattern_matching_no_tracked_file_is_warned_about(self):
        content = VALID + (
            '\n[blast_radius.routes]\ncode = { profile = "default", paths = ["scripts/**", "gone/**"] }\n'
            'docs = "default"\nlib = { profile = "default" }\n')
        result = self.run_command(content, agents=AGENTS)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr,
                         'Warning: blast_radius.routes.code.paths: "gone/**" matches no tracked file.\n')

    def test_a_pattern_matching_only_a_non_ascii_tracked_path_is_not_warned_about(self):
        content = VALID + FAILURE.replace('"migrations/**"', '"donn\u00e9es/**"')
        result = self.run_command(content, tracked=("donn\u00e9es/x.sql",))
        self.assertEqual((result.returncode, result.stderr), (0, ""))

    def test_a_tracked_path_that_is_not_utf8_does_not_crash_the_check(self):
        from unittest import mock

        import project_context

        git_env = {**os.environ, **self.HERMETIC_GIT}
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            subprocess.run(["git", "init", "-q", str(root)], check=True, env=git_env)
            blob = subprocess.run(["git", "-C", str(root), "hash-object", "-w", "--stdin"],
                                  input=b"x", capture_output=True, check=True,
                                  env=git_env).stdout.decode().strip()
            subprocess.run(["git", "-C", str(root), "update-index", "--add", "--cacheinfo",
                            f"100644,{blob},data/caf\xe9".encode("latin-1")],
                           check=True, env=git_env)
            context = {"blast_radius": {"irreversible_failures": [
                {"paths": ["gone/**"], "outcome": "x"}]}}
            with mock.patch.dict(os.environ, self.HERMETIC_GIT):
                warnings = project_context.unmatched_path_warnings(context, root)
        self.assertEqual(len(warnings), 1)
        self.assertIn("gone/**", warnings[0])

    def test_matching_patterns_and_a_context_without_the_section_print_no_warning(self):
        self.assertEqual(self.run_command(VALID + FAILURE).stderr, "")
        self.assertEqual(self.run_command(VALID).stderr, "")

    def test_the_warning_is_skipped_when_the_tracked_files_cannot_be_listed(self):
        for name, options in (("not a checkout", dict(git=False)),
                              ("git missing", dict(env={"PATH": ""}))):
            with self.subTest(name):
                result = self.run_command(VALID + TWO_FAILURES, **options)
                self.assertEqual((result.returncode, result.stderr), (0, ""))

    def test_the_other_modes_do_not_list_tracked_files(self):
        for args in (("--required-approvals",), ("--bootstrap-state",)):
            with self.subTest(args=args):
                result = self.run_command(VALID + TWO_FAILURES, *args)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stderr, "")
        result = self.run_command(VALID + TWO_FAILURES, "--board-owner-or-skip",
                                  "--repository-owner", "example-org",
                                  env={"HAS_BOARD_PAT": "true", "PATH": os.environ["PATH"]})
        self.assertNotIn("matches no tracked file", result.stderr)

    def test_parse_context_never_runs_git(self):
        from unittest import mock

        import project_context

        with mock.patch("subprocess.run", side_effect=AssertionError("ran a command")):
            project_context.parse_context(VALID + TWO_FAILURES)

    def test_this_repositorys_own_context_validates_with_no_warning(self):
        root = Path(__file__).resolve().parent.parent
        if not (root / "project-context.toml").exists():
            self.skipTest("the exported toolkit has no project-context.toml")
        result = subprocess.run([sys.executable, str(SCRIPT), "--root", str(root)],
                                capture_output=True, text=True, check=False, cwd=root)
        self.assertEqual((result.returncode, result.stderr), (0, ""))


if __name__ == "__main__":
    unittest.main()
