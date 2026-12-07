"""Shrink and archive on close, wk show --full, wk reopen, archive rebuild by fsck (FORMAT 15.6)."""
import json

from conftest import git, new


def _close_done(wk, repo, i):
    (repo / "f.txt").write_text("x")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "work")
    return wk("close", i, "--reason", "done", "--proof", "commit:HEAD", "--learned", "it works")


def _arch_files(wk):
    return sorted((wk.store / "archive").rglob("*.md"))


def test_close_shrinks_and_archives(wk, repo):
    i = new(wk, "Big card", "--summary", "long summary", "--when", "criterion one")
    wk("resume", i, "--set", "do the thing")
    wk("note", i, "a note")
    assert wk("prove", i, "1", "unverified:ok").code == 0
    assert _close_done(wk, repo, i).code == 0
    files = _arch_files(wk)
    assert len(files) == 1 and "archive/" in str(files[0])
    arch = files[0].read_text()
    assert "long summary" in arch and "do the thing" in arch and "criterion one" in arch and "state: done" in arch
    _, d = wk.j("show", i, "-l", "2")
    assert "long summary" not in d["text"] and "do the thing" not in d["text"]
    assert "archived: archive/" in d["text"] and "learned: it works" in d["text"]
    _, f = wk.j("show", i, "--full")
    assert "long summary" in f["text"] and "do the thing" in f["text"] and f["full"]
    assert wk("fsck").code == 0 and wk("check").code == 0
    assert wk("ls", "--all").code == 0 and wk("find", "Big").code == 0 and wk("resume", i).code == 0


def test_caveats_and_abstract_survive(wk, repo):
    code, d = wk.j("idea", "Idea", "--abstract", "the abstract")
    i = d["id"]
    wk("note", i, "--section", "Caveats", "be careful")
    assert wk("close", i, "--reason", "dropped", "--why", "no").code == 0
    _, d = wk.j("show", i, "-l", "2")
    assert "the abstract" in d["text"] and "be careful" in d["text"] and "### Summary" in d["text"]
    assert wk("fsck").code == 0


def test_live_cards_never_shrink(wk):
    i = new(wk, "Live", "--summary", "keep")
    wk("claim", i)
    wk("park", i, "--until", "date:2099-01-01", "--resume", "later")
    _, d = wk.j("show", i, "-l", "2")
    assert "keep" in d["text"] and not _arch_files(wk)
    p = new(wk, "Opt", "--option", "--summary", "pool text")
    wk("park", p, "--until", "date:2099-01-01", "--caveats", "c")
    _, d = wk.j("show", p, "-l", "2")
    assert "pool text" in d["text"]


def test_reopen_restores(wk, repo):
    i = new(wk, "Round trip", "--summary", "orig summary", "--when", "crit")
    wk("resume", i, "--set", "next step")
    wk("prove", i, "1", "unverified:ok")
    assert _close_done(wk, repo, i).code == 0
    assert wk("reopen", i).code != 0  # --why needed
    r = wk("reopen", i, "--why", "regressed")
    assert r.code == 0, r
    _, d = wk.j("show", i, "-l", "2")
    assert "state: open" in d["text"] and "orig summary" in d["text"] and "next step" in d["text"]
    assert "closed:" not in d["text"] and "archived:" not in d["text"] and "crit" in d["text"]
    assert not _arch_files(wk)
    assert wk("fsck").code == 0
    # close again: archive again, replaced file
    assert wk("close", i, "--reason", "dropped", "--why", "again").code == 0
    assert len(_arch_files(wk)) == 1 and wk("fsck").code == 0


def test_reopen_option_closed_from_pool(wk):
    i = new(wk, "Pool item", "--option", "--summary", "s")
    assert wk("close", i, "--reason", "dropped", "--why", "x").code == 0
    assert wk("reopen", i, "--why", "back").code == 0
    _, d = wk.j("show", i, "-l", "2")
    assert "state: option" in d["text"] and wk("fsck").code == 0


def test_reopen_shelved_and_refusals(wk):
    i = new(wk, "Shelf", "--option")
    assert wk("reopen", i, "--why", "x").code == 5  # an option is neither closed nor shelved
    wk("park", i, "--until", "date:2099-01-01", "--caveats", "c")
    assert wk("reopen", i, "--why", "back").code == 0
    _, d = wk.j("show", i, "-l", "2")
    assert "state: option" in d["text"] and "resurface" not in d["text"] and not _arch_files(wk)


def test_reopen_format1_closed_card(wk):
    i = new(wk, "Old", "--summary", "s")
    wk("close", i, "--reason", "dropped", "--why", "x")
    # a closed card without `archived` (format-1 style): drop the archive reference by journalled rewrite is not
    # possible; emulate by checking the code path through a card written without archive
    from worktrack.store import Store
    st = Store.discover()
    with st.write([st.group_of(i)], "test") as tx:
        c = tx.card(i)
        c.fields.pop("archived")
        tx.put(c, op="test")
    assert wk("reopen", i, "--why", "back").code == 0
    _, d = wk.j("show", i, "-l", "2")
    assert "state: open" in d["text"] and "closed:" not in d["text"]


def test_fsck_rebuilds_archive(wk, repo):
    i = new(wk, "Arc", "--summary", "precious")
    j = new(wk, "Arc2", "--summary", "also")
    wk("close", i, "--reason", "dropped", "--why", "x")
    wk("close", j, "--reason", "dropped", "--why", "x")
    f = _arch_files(wk)[0]
    good = f.read_text()
    f.write_text("garbage\n")
    r = wk("fsck")
    assert r.code == 6 and "archive-stale" in r.out
    assert wk("fsck", "--repair").code == 0
    assert f.read_text() == good
    f.unlink()
    assert wk("fsck").code == 6
    assert wk("fsck", "--repair").code == 0 and f.read_text() == good
    wk("reopen", i, "--why", "r")
    wk("reopen", j, "--why", "r")
    assert not _arch_files(wk) and wk("fsck").code == 0


def test_merged_archives(wk, repo):
    i = new(wk, "Merge me", "--summary", "m")
    git(repo, "checkout", "-q", "-b", "feat/m")
    (repo / "m.txt").write_text("m")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "m")
    git(repo, "checkout", "-q", "main")
    git(repo, "merge", "-q", "feat/m")
    assert wk("merged", i, "--commit", "feat/m").code == 0
    assert len(_arch_files(wk)) == 1
    _, f = wk.j("show", i, "--full")
    assert "state: done" in f["text"]


def test_archive_dir_not_a_group(wk):
    from worktrack.store import Store
    i = new(wk, "G", "--summary", "s")
    wk("close", i, "--reason", "dropped", "--why", "x")
    st = Store.discover()
    assert not any(k.startswith("archive") for k in st.group_keys())



import pytest


@pytest.mark.parametrize("point", ["after-journal", "after-group"])
def test_crash_during_close_then_repair(wk, point):
    i = new(wk, "Crashy", "--summary", "keep me")
    r = wk.run("close", i, "--reason", "dropped", "--why", "x", env={"WK_CRASH_AT": point})
    assert r.code != 0
    assert wk("fsck", "--repair").code == 0 and wk("fsck").code == 0
    assert len(_arch_files(wk)) == 1
    _, f = wk.j("show", i, "--full")
    assert "keep me" in f["text"]
