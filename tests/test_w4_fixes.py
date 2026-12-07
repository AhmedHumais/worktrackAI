"""0.4.1 field fixes: F-10 async autopush and per-call git timing, F-11 readiness against origin/<branch>,
F-12 the merge check against origin/<target>, F-13 auto-unblock."""
import subprocess
import time

from conftest import git, new
from test_w3_push import _enable
from test_worklist import worktree


def _idle(wk, timeout=30):
    from worktrack import autopush
    end = time.time() + timeout
    while time.time() < end:
        if autopush.idle(wk.store):
            return True
        time.sleep(0.1)
    return False


# --- F-10 -------------------------------------------------------------------------
def test_autopush_is_async_and_coalesced(wk, tmp_path):
    bare, br = _enable(wk, tmp=tmp_path)
    hook = bare / "hooks" / "pre-receive"
    hook.write_text("#!/bin/sh\nsleep 2\n")
    hook.chmod(0o755)
    t = time.monotonic()
    ids = [new(wk, f"n{i}") for i in range(3)]
    assert time.monotonic() - t < 4, "writes must not wait for the push"
    assert git(bare, "rev-parse", "--verify", "-q", br) != git(wk.store, "rev-parse", "HEAD")
    assert _idle(wk)
    assert git(bare, "rev-parse", br) == git(wk.store, "rev-parse", "HEAD")
    assert ids


def test_autopush_async_failure_flagged_by_check(wk, tmp_path):
    bare, br = _enable(wk, tmp=tmp_path)
    git(wk.store, "remote", "set-url", "origin", str(tmp_path / "gone.git"))
    r = wk("new", "x")
    assert r.code == 0 and "autopush failed" not in r.err
    assert _idle(wk)
    c, data = wk.j("check")
    assert any(p["code"] == "unpushed" for p in data.get("problems", []))


def test_unpushed_flagged_without_upstream(wk, tmp_path):
    bare, br = _enable(wk, upstream=False, tmp=tmp_path)
    git(wk.store, "remote", "set-url", "origin", str(tmp_path / "gone.git"))
    wk("new", "x")
    assert _idle(wk)
    assert any(p["code"] == "unpushed" for p in wk.j("check")[1].get("problems", []))


def test_timing_breaks_git_down_per_call(wk, monkeypatch):
    monkeypatch.setenv("WK_TIMING", "1")
    r = wk("new", "timed")
    assert "git add -A" in r.err and "ms" in r.err and "git commit" in r.err


# --- F-11 -------------------------------------------------------------------------
def _origin(repo, tmp_path):
    bare = tmp_path / "up.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(bare)], check=True)
    git(repo, "remote", "add", "origin", str(bare))
    git(repo, "push", "-q", "-u", "origin", "main")
    return bare


def _queued(wk, repo, tmp_path, monkeypatch):
    _origin(repo, tmp_path)
    i = new(wk, "Ship")
    wt = worktree(repo, "wt-r", "feat/r")
    monkeypatch.chdir(wt)
    git(wt, "branch", "--set-upstream-to=origin/main")  # as when a worktree branch is cut from origin/main
    (wt / "r.txt").write_text("r")
    git(wt, "add", "-A")
    git(wt, "commit", "-q", "-m", "r")
    wk("claim", i, "--lane", "alpha")
    assert wk("submit", i).code == 0
    return i, wt


def test_readiness_uses_origin_branch_not_foreign_upstream(wk, repo, tmp_path, monkeypatch):
    i, wt = _queued(wk, repo, tmp_path, monkeypatch)
    assert wk.j("queue")[1]["items"][0]["why"] == ["not pushed"]
    git(wt, "push", "-q", "origin", "feat/r")  # no -u: the upstream stays origin/main
    assert wk.j("queue")[1]["items"][0]["why"] == []
    (wt / "r2.txt").write_text("r")
    git(wt, "add", "-A")
    git(wt, "commit", "-q", "-m", "r2")
    assert wk.j("queue")[1]["items"][0]["why"] == ["unpushed commits"]


# --- F-12 -------------------------------------------------------------------------
def _stale_main(wk, repo, tmp_path):
    """feat/m is merged into origin/main (by another clone); the local main is stale."""
    bare = _origin(repo, tmp_path)
    i = new(wk, "Merge me")
    git(repo, "checkout", "-q", "-b", "feat/m")
    (repo / "m.txt").write_text("m")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "m")
    git(repo, "push", "-q", "origin", "feat/m")
    git(repo, "checkout", "-q", "main")
    other = tmp_path / "other"
    subprocess.run(["git", "clone", "-q", str(bare), str(other)], check=True)
    git(other, "merge", "-q", "origin/feat/m")
    git(other, "push", "-q", "origin", "main")
    return i


def test_merged_checks_origin_target(wk, repo, tmp_path):
    i = _stale_main(wk, repo, tmp_path)
    assert subprocess.run(["git", "merge-base", "--is-ancestor", "feat/m", "main"], cwd=repo).returncode != 0
    r = wk("merged", i, "--commit", "feat/m")
    assert r.code == 0, r


def test_close_checks_origin_target(wk, repo, tmp_path, monkeypatch):
    i = _stale_main(wk, repo, tmp_path)
    git(repo, "checkout", "-q", "feat/m")
    wk("claim", i, "--lane", "alpha")
    assert wk("submit", i).code == 0
    git(repo, "checkout", "-q", "main")
    sha = git(repo, "rev-parse", "feat/m")
    assert wk("close", i, "--reason", "done", "--proof", f"commit:{sha}").code == 0


def test_merged_offline_falls_back_to_local_with_warning(wk, repo, tmp_path):
    i = new(wk, "Merge me")
    git(repo, "checkout", "-q", "-b", "feat/m")
    (repo / "m.txt").write_text("m")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "m")
    git(repo, "checkout", "-q", "main")
    git(repo, "merge", "-q", "feat/m")
    git(repo, "remote", "add", "origin", str(tmp_path / "gone.git"))
    r = wk("merged", i, "--commit", "feat/m")
    assert r.code == 0 and "warning" in r.err and "origin" in r.err


# --- F-13 -------------------------------------------------------------------------
def _row(wk, cid):
    return [x for x in wk("ls").out.splitlines() if cid in x][0]


def _old_close(wk, monkeypatch, cid):
    """Close as a version before 0.4.1 did: nothing unblocks."""
    import worktrack.cli as cli
    with monkeypatch.context() as m:
        m.setattr(cli, "unblock_ready", lambda st: [])
        assert wk("close", cid, "--reason", "dropped", "--why", "t").code == 0


def test_closing_last_blocker_unblocks(wk):
    import json
    a, b = new(wk, "A"), new(wk, "B")
    w = new(wk, "W", "--blocked-by", a, b)
    assert wk("close", a, "--reason", "dropped", "--why", "t").code == 0
    assert "[blocked]" in _row(wk, w) and "(1 live)" in _row(wk, w)
    assert wk("close", b, "--reason", "dropped", "--why", "t").code == 0
    line = _row(wk, w)
    assert "[blocked]" not in line and "(0 live)" not in line and "[open]" in line
    assert "unblock" in wk("show", w, "-l", "2").out
    ev = [json.loads(x) for p in (wk.store / "journal").rglob("*.jsonl") for x in p.read_text().splitlines()]
    assert any(e.get("op") == "unblock" and e.get("id") == w for e in ev)
    assert wk("fsck").code == 0


def test_fsck_repairs_older_stuck_blocked(wk, monkeypatch):
    a = new(wk, "A")
    w = new(wk, "W", "--blocked-by", a)
    _old_close(wk, monkeypatch, a)
    assert "[blocked]" in _row(wk, w)
    assert wk("fsck").code != 0
    assert wk("fsck", "--repair").code == 0
    assert "[blocked]" not in _row(wk, w)
    assert wk("fsck").code == 0


def test_now_unblocks_stuck(wk, monkeypatch):
    a = new(wk, "A")
    w = new(wk, "W", "--blocked-by", a)
    _old_close(wk, monkeypatch, a)
    assert "[blocked]" in _row(wk, w)
    wk("now")
    assert "[blocked]" not in _row(wk, w)
