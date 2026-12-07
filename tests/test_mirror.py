"""wk mirror: generated views kept as files, refused over hand edits."""
from conftest import new


def _first(p):
    return p.read_text().split("\n")[0]


def test_created_updated_header(wk, repo):
    assert wk("mirror", "--add", "notes/LIST.md", "list").code == 0
    f = repo / "notes" / "LIST.md"
    assert f.exists()
    import re
    assert re.match(r"^<!-- wk-mirror sha=[0-9a-f]{16}\b", _first(f))
    i = new(wk, "mirrored thing")
    assert i in f.read_text()
    assert wk("check").code == 0


def test_hand_edit_refused_then_forced(wk, repo):
    wk("mirror", "--add", "M.md", "list")
    f = repo / "M.md"
    f.write_text(f.read_text() + "my note\n")
    i = new(wk, "after edit")
    assert i not in f.read_text() and "my note" in f.read_text()
    r = wk("check")
    assert r.code == 6 and "mirror-edited" in r.out and "wk mirror --force M.md" in r.out
    d = wk("mirror", "--show", "M.md")
    assert "my note" in d.out and i in d.out
    assert wk("mirror").code == 6  # still refused
    assert wk("mirror", "--force", "M.md").code == 0
    assert i in f.read_text() and "my note" not in f.read_text()
    assert wk("check").code == 0


def test_foreign_file_not_clobbered(wk, repo):
    (repo / "X.md").write_text("mine\n")
    wk("mirror", "--add", "X.md", "list")
    assert (repo / "X.md").read_text() == "mine\n"
    assert "mirror-edited" in wk("check").out


def test_whitelist_and_add_remove(wk, repo):
    r = wk("mirror", "--add", "Z.md", "claim x")
    assert r.code == 2 and "not a mirrorable view" in r.err
    assert wk("mirror", "--add", "Z.md", "evidence ls").code == 0
    assert wk("mirror", "--add", "Y.md", "pool --all").code == 0
    cfg = (wk.store / "config.toml").read_text()
    assert '"Z.md" = "evidence ls"' in cfg and "# worktrack store configuration" in cfg
    assert wk("mirror", "--remove", "Z.md").code == 0
    assert '"Z.md"' not in (wk.store / "config.toml").read_text()
    assert (repo / "Z.md").exists()  # the file stays
    assert "Y.md" in wk("mirror").out
    assert wk("mirror", "--remove", "nope.md").code == 3


def test_no_code_repo_commit(wk, repo):
    from conftest import git
    n = git(repo, "rev-list", "--count", "HEAD")
    wk("mirror", "--add", "M.md", "now")
    new(wk, "t")
    assert git(repo, "rev-list", "--count", "HEAD") == n
