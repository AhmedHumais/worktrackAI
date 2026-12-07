#!/usr/bin/env python3
"""Refuse a commit whose staged content (or message) contains a deny-listed string.

The deny-list lives OUTSIDE the repository; its path is given by the env var
WK_DENYLIST (one entry per line, '#' starts a comment). Entries made only of
letters and digits match as whole words, case-insensitive; any other entry
(a path, a domain) matches as a case-insensitive substring.

Usage:
  denylist_check.py --staged          check the staged files (pre-commit)
  denylist_check.py --file PATH ...   check the given files (commit-msg, manual)
Set WK_DENYLIST=off to skip the check explicitly.
"""
import os
import re
import subprocess
import sys


def load_patterns(path):
    pats = []
    with open(path, encoding="utf-8") as f:
        for raw in f:
            entry = raw.split("#", 1)[0].strip()
            if not entry:
                continue
            if entry.isalnum():
                pats.append((entry, re.compile(r"(?<![A-Za-z0-9])" + re.escape(entry) + r"(?![A-Za-z0-9])", re.I)))
            else:
                pats.append((entry, re.compile(re.escape(entry), re.I)))
    return pats


def staged_files():
    out = subprocess.run(["git", "diff", "--cached", "--name-only", "--diff-filter=ACMR", "-z"],
                         check=True, capture_output=True).stdout
    for name in out.split(b"\0"):
        if name:
            name = name.decode("utf-8", "surrogateescape")
            blob = subprocess.run(["git", "show", ":" + name], check=True, capture_output=True).stdout
            yield name, blob.decode("utf-8", "replace")


def given_files(paths):
    for p in paths:
        with open(p, encoding="utf-8", errors="replace") as f:
            # only the base name counts: the directory is local (a commit message lives under .git/)
            yield os.path.basename(p), f.read()


def main(argv):
    path = os.environ.get("WK_DENYLIST", "")
    if path == "off":
        return 0
    if not path or not os.path.isfile(path):
        sys.stderr.write("denylist: WK_DENYLIST is not set or not a file.\n"
                         "  fix: export WK_DENYLIST=/path/to/denylist.txt   (or WK_DENYLIST=off to skip)\n")
        return 1
    pats = load_patterns(path)
    if argv[:1] == ["--staged"]:
        items = staged_files()
    elif argv[:1] == ["--file"]:
        items = given_files(argv[1:])
    else:
        sys.stderr.write(__doc__)
        return 2
    hits = 0
    for name, text in items:
        # the name itself counts too
        for lineno, line in enumerate([name] + text.splitlines()):
            for entry, rx in pats:
                if rx.search(line):
                    where = f"{name}:{lineno}" if lineno else f"{name} (file name)"
                    sys.stderr.write(f"denylist: '{entry}' found in {where}\n")
                    hits += 1
    if hits:
        sys.stderr.write(f"denylist: {hits} hit(s); remove them before committing.\n")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
