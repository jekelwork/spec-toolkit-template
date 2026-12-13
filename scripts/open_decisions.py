#!/usr/bin/env python3
"""Keep the one "Open decisions" comment of an issue.

    python3 scripts/open_decisions.py set ISSUE --file ITEMS.md
    python3 scripts/open_decisions.py show ISSUE

`set` creates the comment marked `<!-- open-decisions -->` with the file's text, or edits the
existing one in place; an empty file deletes it (the file may be at most 64 KB). `show` prints the
items. Only a comment that starts with the marker and was written by the user `gh` is logged in as
counts; every other comment is ignored, never read or edited. When two such comments exist the
command refuses and names both. Exit 0; 1 refused; 2 Git or GitHub failed. See scripts/README.md.
"""

import argparse
import json
from pathlib import Path
import sys

import blast_radius
import display_text
import start_work

MARKER = "<!-- open-decisions -->"
MAX_FILE_BYTES = 64 * 1024


class Refused(Exception):
    """A rule stops the command (exit 1)."""


class Failed(Exception):
    """Git or GitHub could not be read or written (exit 2)."""


def repository(root):
    """The API path of the repository `gh` uses, after checking `origin` names the same one."""
    try:
        api = blast_radius.repository_api()
        repo = api.removeprefix("repos/")
        start_work.check_origin(root, repo)
        start_work.check_host(root, blast_radius.gh_read(
            "the repository URL", "repo", "view", "--json", "url", "--jq", ".url").strip())
    except blast_radius.ReadError as error:
        raise Failed(str(error)) from None
    except start_work.Refused as error:
        raise Refused(str(error)) from None
    except start_work.Failed as error:
        raise Failed(str(error)) from None
    return api


def current_login():
    """The login of the user `gh` is logged in as: the Open decisions comment is theirs."""
    try:
        login = blast_radius.gh_read("the gh user", "api", "user", "--jq", ".login").strip()
    except blast_radius.ReadError as error:
        raise Failed(str(error)) from None
    if not login:
        raise Failed("Could not read the gh user: GitHub's answer was empty")
    return login


def read_comments(api, number):
    result = blast_radius.gh(
        "api", "--paginate", f"{api}/issues/{number}/comments?per_page=100", "--jq",
        ".[] | {id, body, author_association, login: .user.login}", check=False)
    if result.returncode != 0:
        raise Failed(f"Could not read the comments of #{number}: {result.stderr.strip()}")
    try:
        return [json.loads(line) for line in result.stdout.splitlines()]
    except ValueError:
        raise Failed(f"Could not read the comments of #{number}: GitHub's answer was not "
                     "understood") from None


def marked(comments, login):
    """The comments of `login` that start with the marker."""
    return [c for c in comments
            if c.get("login") == login and (c.get("body") or "").startswith(MARKER)]


def items_of(comment):
    """The items of a marked comment: its lines without the marker, trimmed at both ends."""
    lines = [line for line in comment["body"].replace("\r\n", "\n").split("\n")
             if line.strip() != MARKER]
    text = "\n".join(lines).strip()
    return text.split("\n") if text else []


def one_comment(comments, number, login):
    """The one marked comment of an issue, None when there is none; two are a refusal."""
    found = marked(comments, login)
    if len(found) > 1:
        ids = " and ".join(f"comment {c['id']} (by {c.get('login') or 'unknown'})" for c in found)
        raise Refused(f"#{number} has two Open decisions comments: {ids}. Delete one, then run "
                      "this again.")
    return found[0] if found else None


def write(*args, what):
    result = blast_radius.gh("api", *args, check=False)
    if result.returncode != 0:
        raise Failed(f"Could not {what}: {result.stderr.strip()}")


def set_items(api, number, path):
    try:
        data = Path(path).read_bytes()
        if len(data) > MAX_FILE_BYTES:
            raise Refused(f"{path} is larger than 64 KB. Keep the items short.")
        text = data.decode("utf-8").strip()
    except OSError as error:
        raise Refused(f"Cannot read {path}: {error.strerror or error}") from None
    except UnicodeDecodeError:
        raise Refused(f"Cannot read {path}: not UTF-8 text") from None
    if MARKER in text:
        raise Refused(f"{path} contains {MARKER}; the command adds the marker itself.")
    existing = one_comment(read_comments(api, number), number, current_login())
    comments = f"{api}/issues/comments/{existing['id']}" if existing else None
    if not text:
        if existing:
            write("-X", "DELETE", comments, what=f"delete the comment on #{number}")
            print(f"Deleted the Open decisions comment of #{number}.")
        else:
            print(f"#{number} has no Open decisions comment; nothing to delete.")
        return
    body = f"{MARKER}\n{text}"
    if existing:
        write("-X", "PATCH", comments, "-f", f"body={body}", what=f"edit the comment on #{number}")
        print(f"Edited the Open decisions comment of #{number}.")
    else:
        write("-X", "POST", f"{api}/issues/{number}/comments", "-f", f"body={body}",
              what=f"comment on #{number}")
        print(f"Created the Open decisions comment of #{number}.")


def show_items(api, number):
    existing = one_comment(read_comments(api, number), number, current_login())
    lines = items_of(existing) if existing else []
    if not lines:
        print("none")
    for line in lines:
        print(display_text.printable(f"> {line}"))


def build_parser():
    parser = blast_radius.Parser(description=__doc__.split("\n\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)
    set_parser = commands.add_parser("set", help="create, edit or (empty file) delete the comment")
    set_parser.add_argument("issue", type=display_text.int_argument, metavar="ISSUE")
    set_parser.add_argument("--file", required=True, metavar="ITEMS.md")
    show = commands.add_parser("show", help="print the items")
    show.add_argument("issue", type=display_text.int_argument, metavar="ISSUE")
    return parser


def main(argv=None, root=None):
    try:
        args = build_parser().parse_args(argv)
        where = Path(root) if root else Path(start_work.git_output(Path.cwd(), "rev-parse",
                                                                   "--show-toplevel"))
        api = repository(where)
        if args.command == "set":
            set_items(api, args.issue, args.file)
        else:
            show_items(api, args.issue)
    except (Refused, blast_radius.UsageError) as error:
        print(display_text.printable_lines(f"Refused: {error}"), file=sys.stderr)
        return 1
    except (Failed, start_work.Failed, OSError) as error:
        print(display_text.printable_lines(f"Error: {error}"), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
