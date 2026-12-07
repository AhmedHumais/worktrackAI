"""wk digest (W2-7): a short Markdown summary for a phone, to stdout, a file or a GitHub issue body."""
import os
import stat

from conftest import new

NOW = "2030-01-10T12:00:00Z"
OLD = "2030-01-01T10:00:00Z"   # before the 7-day window of NOW
RECENT = "2030-01-09T10:00:00Z"  # inside the 7-day window, outside the 24 h one


def at(monkeypatch, when):
    monkeypatch.setenv("WK_NOW", when)


def test_sections_and_counts_present(wk, monkeypatch):
    at(monkeypatch, OLD)
    new(wk, "queued item")
    at(monkeypatch, NOW)
    r = wk("digest", "--since", "7d")
    assert r.code == 0, r
    out = r.out.rstrip("\n").split("\n")
    assert out[0] == "# testproj digest · 2030-01-10 (last 7d)"
    assert out[2].startswith("Live 1 · active 0 · parked 0 · blocked 0 · regressed 0")
    assert out[3] == "Pool 0 (option 0, shelved 0)"
    heads = [ln for ln in out if ln.startswith("## ")]
    assert heads == ["## Done since", "## New since", "## Stale / needs attention", "## Top of queue",
                     "## Evidence since"]
    assert any("queued item" in ln for ln in out)  # New since and Top of queue


def test_closed_item_in_window_is_done_and_old_one_is_not(wk, monkeypatch):
    at(monkeypatch, OLD)
    old = new(wk, "closed long ago")
    recent = new(wk, "closed last week")
    assert wk("close", old, "--reason", "dropped", "--why", "test").code == 0
    at(monkeypatch, RECENT)
    assert wk("close", recent, "--reason", "dropped", "--why", "test").code == 0
    at(monkeypatch, NOW)
    code, d = wk.j("digest", "--since", "7d")
    assert code == 0, d
    done_ids = [x["id"] for x in d["done"]]
    assert recent in done_ids
    assert old not in done_ids
    text = wk("digest", "--since", "7d").out
    done_block = text.split("## Done since")[1].split("## New since")[0]
    assert recent in done_block and old not in done_block


def test_json_gives_the_sections_as_data(wk, monkeypatch):
    at(monkeypatch, NOW)
    new(wk, "one")
    code, d = wk.j("digest")
    assert code == 0
    assert d["window"] == "24h" and d["project"] == "testproj"
    for key in ("counts", "done", "new", "stale", "check-codes", "queue", "evidence"):
        assert key in d
    assert d["counts"]["live"] == 1 and d["counts"]["pool"] == 0
    assert [x["title"] for x in d["queue"]] == ["one"]


def test_out_file_writes_the_same_text_atomically(wk, monkeypatch, tmp_path):
    at(monkeypatch, NOW)
    new(wk, "one")
    target = tmp_path / "digest.md"
    r = wk("digest", "--out", f"file:{target}")
    assert r.code == 0, r
    assert target.read_text(encoding="utf-8") == wk("digest").out
    assert not [p for p in tmp_path.iterdir() if p.name.endswith(".tmp")]


def test_gh_issue_receives_the_body(wk, monkeypatch, tmp_path):
    at(monkeypatch, NOW)
    new(wk, "one")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    saved_in, saved_args = tmp_path / "stdin.txt", tmp_path / "args.txt"
    gh = bindir / "gh"
    gh.write_text(f"#!/bin/sh\nprintf '%s\\n' \"$@\" > '{saved_args}'\ncat > '{saved_in}'\n", encoding="utf-8")
    gh.chmod(gh.stat().st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ['PATH']}")
    r = wk("digest", "--out", "gh-issue:7")
    assert r.code == 0, r
    assert saved_args.read_text().split() == ["issue", "edit", "7", "--body-file", "-"]
    assert saved_in.read_text(encoding="utf-8") == wk("digest").out


def test_gh_missing_is_an_error_with_a_fix(wk, monkeypatch, tmp_path):
    at(monkeypatch, NOW)
    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    code, d = wk.j("digest", "--out", "gh-issue:7")
    assert code != 0
    assert d["fix"] == "install the GitHub CLI (gh) or use --out file:<path>"


def test_digest_is_deterministic_and_at_most_60_lines(wk, monkeypatch):
    at(monkeypatch, NOW)
    for i in range(12):
        new(wk, f"queued item number {i} with a fairly long title to test the line length limit")
    first = wk("digest", "--since", "7d").out
    assert first == wk("digest", "--since", "7d").out
    assert len(first.rstrip("\n").split("\n")) <= 60
    assert "… 6 more" in first
