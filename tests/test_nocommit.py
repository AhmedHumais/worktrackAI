"""wk init --store: a store outside the code repository; nothing in the repository is touched."""
import subprocess

from conftest import git, new


def _snap(repo):
    return (git(repo, "status", "--porcelain", "--ignored"), git(repo, "log", "--oneline"),
            (repo / ".git" / "info" / "exclude").read_text())


def test_store_outside_touches_nothing(repo, capsys, monkeypatch, tmp_path):
    from conftest import Wk
    store = tmp_path / "stores" / "p"
    before = _snap(repo)
    w = Wk(repo, capsys)
    r = w("init", "--prefix", "tp", "--store", str(store))
    assert r.code == 0 and "WK_STORE" in r.out, r
    monkeypatch.setenv("WK_STORE", str(store))
    i = new(w, "outside item", "--summary", "s")
    assert w("claim", i).code == 0
    assert _snap(repo) == before
    assert not (store / ".git").exists()  # autocommit off, no repository there either
    assert "autocommit = false" in (store / "config.toml").read_text()
    assert f'code_root = "{repo.resolve()}"' in (store / "config.toml").read_text()
    assert list((store / "journal").rglob("*")), "journal is the audit trail"


def test_code_root_resolves_refs_and_branch(repo, capsys, monkeypatch, tmp_path):
    from conftest import Wk
    store = tmp_path / "s2"
    (repo / "src.txt").write_text("a\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "src")
    w = Wk(repo, capsys)
    assert w("init", "--prefix", "tp", "--store", str(store)).code == 0
    monkeypatch.setenv("WK_STORE", str(store))
    from worktrack.store import Store
    st = Store.discover(tmp_path)  # cwd outside the repository: code_root still the repo
    assert st.code_root == str(repo.resolve())
    i = new(w, "with ref")
    r = w("claim", i)
    assert r.code == 0, r
    assert "main" in w("show", i).out


def test_store_git_variant_commits_in_store_only(repo, capsys, monkeypatch, tmp_path):
    from conftest import Wk
    store = tmp_path / "s3"
    before = _snap(repo)
    w = Wk(repo, capsys)
    assert w("init", "--prefix", "tp", "--store", str(store), "--git").code == 0
    monkeypatch.setenv("WK_STORE", str(store))
    new(w, "one")
    assert (store / ".git").exists()
    assert int(git(store, "rev-list", "--count", "HEAD")) >= 2
    assert _snap(repo) == before


def test_store_refuses_agent_files_and_git_alone(repo, capsys, tmp_path):
    from conftest import Wk
    w = Wk(repo, capsys)
    assert w("init", "--store", str(tmp_path / "x"), "--agent-files").code == 2
    assert w("init", "--git").code == 2
    assert not (repo / ".works").exists() and not (repo / "AGENTS.md").exists()


def test_old_stores_unchanged(wk):
    assert "code_root" not in (wk.store / "config.toml").read_text()
    assert wk.store.joinpath(".git").exists()
