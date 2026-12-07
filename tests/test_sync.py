"""wk sync: two machines, one bare remote, journal-aware merge (AT23)."""
import json
import os

import pytest

from conftest import GIT_ENV, Wk, git, new
from worktrack import cli, journal
from worktrack.store import Store


class Machine:
    def __init__(self, name, root, capsys, monkeypatch):
        self.name, self.root, self.capsys, self.mp = name, root, capsys, monkeypatch
        self.w = Wk(root, capsys)

    def __call__(self, *args):
        self.mp.chdir(self.root)
        self.mp.setenv("WK_WRITER", self.name)
        return self.w(*args)

    @property
    def store(self):
        return self.root / ".works"

    def store_git(self, *a):
        return git(self.store, *a)


@pytest.fixture
def two(tmp_path, repo, wk, capsys, monkeypatch):
    bare = tmp_path / "remote.git"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(bare))
    a = Machine("hosta", repo, capsys, monkeypatch)
    ids = [new(wk, "first item"), new(wk, "second item")]
    git(a.store, "branch", "-M", "main")
    git(a.store, "remote", "add", "origin", str(bare))
    git(a.store, "push", "-q", "-u", "origin", "main")
    bdir = tmp_path / "projb"
    bdir.mkdir()
    git(bdir, "init", "-q", "-b", "main")
    git(tmp_path, "clone", "-q", str(bare), str(bdir / ".works"))
    b = Machine("hostb", bdir, capsys, monkeypatch)
    a("fsck", "--repair")
    b("fsck", "--repair")
    return a, b, ids, bare


def group_text(m):
    return "".join(p.read_text() for p in sorted((m.store / "groups").rglob("*.md")))


def test_both_edit_same_group(two):
    a, b, (i1, i2), bare = two
    assert b("sync").code == 0
    assert a("note", i1, "note from A").code == 0
    assert a("claim", i2).code == 0
    j, _ = a.w.j("new", "new on A")
    assert b("note", i1, "note from B").code == 0
    r = b("new", "new on B")
    assert r.code == 0
    assert a("sync").code == 0, a("sync")
    r = b("sync")
    assert r.code == 0, r
    assert a("sync").code == 0
    for m in (a, b):
        txt = group_text(m)
        assert "note from A" in txt and "note from B" in txt
        assert "new on A" in txt and "new on B" in txt
        r = m("show", i2)
        assert "active" in r.out
        assert m("fsck").code == 0, m("fsck")
        assert m.store_git("rev-list", "--count", "@{upstream}..HEAD") == "0"
    assert group_text(a) == group_text(b)
    evs = [json.dumps(e, sort_keys=True) for e in journal.events(a.store)]
    assert len(evs) == len(set(evs))


def test_free_text_conflict_kept_both_and_flagged(two):
    a, b, (i1, _), _ = two
    assert a("note", i1, "summary from A", "--section", "Summary", "--replace").code == 0
    assert b("note", i1, "summary from B", "--section", "Summary", "--replace").code == 0
    assert a("sync").code == 0
    r = b("sync")
    assert r.code == 6, r  # problems: a sync-conflict is reported
    assert "sync-conflict" in r.out
    txt = group_text(b)
    assert "summary from A" in txt and "summary from B" in txt
    chk = b("check", "--json")
    assert "sync-conflict" in chk.out
    assert b.store_git("rev-list", "--count", "@{upstream}..HEAD") == "0"
    assert b("fsck").code == 0


def test_move_and_edit_across_machines(two):
    a, b, (i1, _), _ = two
    assert b("note", i1, "edit while moved").code == 0
    assert a("mv", i1, "elsewhere").code == 0
    assert a("sync").code == 0
    assert b("sync").code == 0
    assert a("sync").code == 0
    for m in (a, b):
        assert (m.store / "groups" / "elsewhere.md").exists()
        assert "edit while moved" in (m.store / "groups" / "elsewhere.md").read_text()
        assert group_text(m).count(f"## {i1} ") == 1
        assert m("fsck").code == 0


def test_push_retry_when_remote_moved(two, tmp_path, monkeypatch):
    a, b, (i1, _), bare = two
    assert a("note", i1, "from A").code == 0
    # the remote moves between A's fetch and push: simulate by a hook that pushes from B once
    calls = {"n": 0}
    import worktrack.commands.sync as sync
    real = sync.integrate

    def racing(st, remote, branch, up_ref, report):
        real(st, remote, branch, up_ref, report)
        if calls["n"] == 0:
            calls["n"] = 1
            assert b("note", i1, "from B").code == 0
            git(b.store, "push", "-q")
    monkeypatch.setattr(sync, "integrate", racing)
    r = a("sync")
    assert r.code == 0, r
    assert calls["n"] == 1
    assert a.store_git("rev-list", "--count", "@{upstream}..HEAD") == "0"
    txt = group_text(a)
    assert "from A" in txt and "from B" in txt
    assert git(bare, "log", "--oneline", "main").count("\n") >= 2


def test_no_upstream(wk, repo):
    r = wk("sync")
    assert r.code != 0
    assert "upstream" in r.err and "remote add" in r.err


def test_id_collision_is_loud(two):
    a, b, _, _ = two
    ga = a.store / "groups" / "inbox.md"
    gb = b.store / "groups" / "inbox.md"
    # same id, different items, both added on each side
    card = "## tp-zz9 · {t}\nstate: open · kind: work · rank: 0009999 · rev: 1\n### Summary\n### Close when\n### Resume\n### Log\n### Links\n<!-- /tp-zz9 -->\n"
    for m, t in ((a, "alpha"), (b, "beta")):
        g = m.store / "groups" / "other.md"
        g.write_text("# groups/other\n\n" + card.format(t=t))
        git(m.store, "add", "-A")
        git(m.store, "commit", "-q", "-m", "x")
    assert a("sync").code == 0
    r = b("sync")
    assert r.code != 0 and "same id" in r.err
    assert "beta" in (b.store / "groups" / "other.md").read_text()
    assert b.store_git("status", "--porcelain") == ""
