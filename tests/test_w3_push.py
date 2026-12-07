import subprocess

from conftest import git


def _enable(wk, remote=True, upstream=True, tmp=None):
    cfg = wk.store / "config.toml"
    cfg.write_text(cfg.read_text().replace("autocommit = true\n", "autocommit = true\nautopush = true\n"))
    git(wk.store, "add", "-A")
    git(wk.store, "commit", "-q", "-m", "cfg")
    if remote:
        bare = tmp / "origin.git"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(bare)], check=True)
        git(wk.store, "remote", "add", "origin", str(bare))
        br = git(wk.store, "rev-parse", "--abbrev-ref", "HEAD")
        if upstream:
            git(wk.store, "push", "-q", "-u", "origin", br)
        return bare, br


def _idle(wk):
    import time

    from worktrack import autopush
    end = time.time() + 30
    while time.time() < end and not autopush.idle(wk.store):
        time.sleep(0.1)


def test_autopush_pushes(wk, tmp_path):
    bare, br = _enable(wk, tmp=tmp_path)
    r = wk("new", "pushed item")
    assert r.code == 0 and "warning" not in r.err
    _idle(wk)
    assert git(bare, "rev-parse", br) == git(wk.store, "rev-parse", "HEAD")


def test_autopush_no_upstream_uses_origin(wk, tmp_path):
    bare, br = _enable(wk, upstream=False, tmp=tmp_path)
    assert wk("new", "x").code == 0
    _idle(wk)
    assert git(bare, "rev-parse", br) == git(wk.store, "rev-parse", "HEAD")


def test_autopush_failure_warns_not_fails(wk, tmp_path):
    bare, br = _enable(wk, tmp=tmp_path)
    git(wk.store, "remote", "set-url", "origin", str(tmp_path / "gone.git"))
    r = wk("new", "x")
    assert r.code == 0 and "autopush failed" not in r.err  # async since 0.4.1: `wk check` reports it
    _idle(wk)
    c, data = wk.j("check")
    assert any(p["code"] == "unpushed" for p in data.get("problems", []))


def test_autopush_no_remote_silent(wk, tmp_path):
    _enable(wk, remote=False)
    r = wk("new", "x")
    assert r.code == 0 and r.err == ""
    assert "unpushed" not in wk("check").out


def test_autopush_off_default_no_push(wk, tmp_path):
    bare = tmp_path / "o.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(bare)], check=True)
    git(wk.store, "remote", "add", "origin", str(bare))
    assert wk("new", "x").code == 0
    assert git(bare, "for-each-ref") == ""
    assert "unpushed" not in wk("check").out
