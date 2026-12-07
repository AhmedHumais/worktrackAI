"""W3 minor items: caller-relative links in `wk list`, revert-of-revert proofs, sync with an embedded store."""
import json
import os

import pytest

from conftest import GIT_ENV, Wk, git, new
from worktrack.commands import mcp


# --- 1. links relative to the caller ----------------------------------------------------------------------------

def test_list_links_relative_to_cwd(wk, repo):
    i = new(wk, "Linked item")
    r = wk("list")
    assert "](.works/groups/" in r.out, r.out  # store lies under the cwd: relative to it, not store-relative
    sub = repo / "sub"
    sub.mkdir()
    os.chdir(sub)
    r = wk("list")
    assert f"]({os.path.realpath(repo)}/.works/groups/" in r.out, r.out  # store above the cwd: absolute (as `wk context`)
    assert i in r.out


def test_list_links_absolute_outside_store(wk, repo, tmp_path, monkeypatch):
    new(wk, "Linked item")
    other = tmp_path / "elsewhere"
    other.mkdir()
    monkeypatch.chdir(other)
    monkeypatch.setenv("WK_STORE", str(repo / ".works"))
    r = wk("list")
    assert f"]({os.path.realpath(repo)}/.works/groups/" in r.out, r.out


def test_mcp_worklist_resource_relative_to_server_cwd(wk, repo, monkeypatch):
    new(wk, "Linked item")
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    txt = mcp.read_resource("wk://worklist")["contents"][0]["text"]
    assert "](.works/groups/" in txt, txt
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(repo))
    sub = repo / "sub"
    sub.mkdir()
    monkeypatch.chdir(sub)
    txt = mcp.read_resource("wk://worklist")["contents"][0]["text"]
    assert "](.works/groups/" in txt, txt  # the server works from the project dir, then restores the cwd
    assert os.getcwd() == str(sub)


# --- 2. revert chains -------------------------------------------------------------------------------------------

def _commit(repo, name, text="x"):
    (repo / name).write_text(text)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", f"add {name}")
    return git(repo, "rev-parse", "HEAD")


def _revert(repo, sha):
    git(repo, "revert", "--no-edit", sha)
    return git(repo, "rev-parse", "HEAD")


def _status(wk, i):
    f = [f for f in wk.j("proofs")[1]["findings"] if f["id"] == i]
    return f[0] if f else None


@pytest.mark.parametrize("depth", [1, 2, 3, 4, 5])
def test_revert_chain_parity(wk, repo, depth):
    i = new(wk, "A")
    sha = _commit(repo, "a.txt")
    assert wk("close", i, "--reason", "done", "--proof", f"commit:{sha}").code == 0
    last = sha
    for _ in range(depth):
        last = _revert(repo, last)
    f = _status(wk, i)
    if depth % 2:
        assert f["status"] == "reverted" and f["by"] == last
        code, d = wk.j("proofs", "--apply")
        assert wk.j("show", i)[1]["state"] == "regressed"
    else:
        assert f["status"] == "ok" and f["by"] is None
        code, d = wk.j("proofs", "--apply")
        assert d["changes"] == [] and wk.j("show", i)[1]["state"] == "done"


def test_revert_of_revert_with_later_unrelated_commits(wk, repo):
    i = new(wk, "A")
    sha = _commit(repo, "a.txt")
    assert wk("close", i, "--reason", "done", "--proof", f"commit:{sha}").code == 0
    r1 = _revert(repo, sha)
    _commit(repo, "b.txt")
    _revert(repo, r1)
    _commit(repo, "c.txt")
    assert _status(wk, i)["status"] == "ok"


# --- 3. sync with a store tracked by the code repository ----------------------------------------------------------

class Machine:
    def __init__(self, name, root, capsys, monkeypatch):
        self.name, self.root, self.mp = name, root, monkeypatch
        self.w = Wk(root, capsys)

    def __call__(self, *args):
        self.mp.chdir(self.root)
        self.mp.setenv("WK_WRITER", self.name)
        return self.w(*args)


@pytest.fixture
def emb(tmp_path, repo, capsys, monkeypatch):
    a = Machine("hosta", repo, capsys, monkeypatch)
    assert a("init", "--prefix", "tp", "--name", "emb", "--embedded").code == 0
    assert "autocommit = false" in (repo / ".works" / "config.toml").read_text()
    ids = [a.w.j("new", t)[1]["id"] for t in ("first item", "second item")]
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "store")
    bare = tmp_path / "remote.git"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(bare))
    git(repo, "remote", "add", "origin", str(bare))
    git(repo, "push", "-q", "-u", "origin", "main")
    bdir = tmp_path / "projb"
    git(tmp_path, "clone", "-q", str(bare), str(bdir))
    b = Machine("hostb", bdir, capsys, monkeypatch)
    return a, b, ids


def groups(m):
    return "".join(p.read_text() for p in sorted((m.root / ".works" / "groups").rglob("*.md")))


def test_embedded_sync_merges_both_sides(emb):
    a, b, (i1, i2) = emb
    assert a("note", i1, "note from A").code == 0  # autocommit off: left uncommitted in the code repo
    assert b("note", i1, "note from B").code == 0
    assert b("new", "new on B").code == 0
    r = a("sync")
    assert r.code == 0, r
    assert b("sync").code == 0
    assert a("sync").code == 0
    for m in (a, b):
        txt = groups(m)
        assert "note from A" in txt and "note from B" in txt and "new on B" in txt
        assert m("fsck").code == 0
        assert git(m.root, "rev-list", "--count", "@{upstream}..HEAD") == "0"
    assert groups(a) == groups(b)


def test_embedded_sync_leaves_other_code_changes_alone(emb):
    a, b, (i1, _) = emb
    (a.root / "wip.txt").write_text("uncommitted code\n")
    (a.root / "README.txt").write_text("edited code\n")
    assert a("note", i1, "note from A").code == 0
    assert a("sync").code == 0
    st = git(a.root, "status", "--porcelain")
    assert "wip.txt" in st and "README.txt" in st and ".works" not in st
    assert "README.txt" not in git(a.root, "show", "--stat", "--format=", "HEAD")
    assert b("sync").code == 0
    assert "note from A" in groups(b)


def test_embedded_closed_on_one_side_edited_on_the_other(emb):
    a, b, (i1, i2) = emb
    assert a("close", i1, "--reason", "done", "--proof", "unverified:test").code == 0
    assert b("note", i1, "late note from B").code == 0
    assert b("claim", i2).code == 0
    assert a("sync").code == 0
    r = b("sync")
    assert r.code in (0, 6), r
    assert a("sync").code in (0, 6)
    for m in (a, b):
        d = m.w.j("show", i1)[1]
        assert d["state"] == "done", d  # the explicit close is not silently undone
        assert "late note from B" in groups(m)  # and the edit is not lost
        assert m.w.j("show", i2)[1]["state"] == "active"
        assert m("fsck").code == 0
        assert git(m.root, "rev-list", "--count", "@{upstream}..HEAD") == "0"
    assert groups(a) == groups(b)


def test_embedded_edit_on_closer_side_state_change_on_other(emb):
    a, b, (i1, _) = emb
    assert a("note", i1, "edit on A").code == 0
    assert b("close", i1, "--reason", "done", "--proof", "unverified:test").code == 0
    assert a("sync").code == 0
    assert b("sync").code in (0, 6)
    assert a("sync").code in (0, 6)
    for m in (a, b):
        assert m.w.j("show", i1)[1]["state"] == "done"
        assert "edit on A" in groups(m)
    assert groups(a) == groups(b)
