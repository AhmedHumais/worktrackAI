"""Wave 3 integration: the patch-id cache of the proof check."""
import json

from conftest import git
from worktrack import gitinfo, proofgit


def _commit(repo, name, text):
    (repo / name).write_text(text)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", f"add {name}")
    return git(repo, "rev-parse", "HEAD").strip() if isinstance(git(repo, "rev-parse", "HEAD"), str) else None


def test_patch_id_cache_is_incremental(repo):
    _commit(repo, "a.txt", "a\n")
    s1 = proofgit.Scan(str(repo), "main")
    p1 = s1.pids()
    cache = gitinfo.common_dir(str(repo)) + "/worktrack-patch-ids.json"
    data = json.loads(open(cache).read())
    assert data["head"] == gitinfo.resolve_commit(str(repo), "main") and data["pids"] == p1
    _commit(repo, "b.txt", "b\n")
    p2 = proofgit.Scan(str(repo), "main").pids()
    assert len(p2) == len(p1) + 1 and set(p1.items()) <= set(p2.items())
    assert json.loads(open(cache).read())["head"] == gitinfo.resolve_commit(str(repo), "main")
    # a rewritten target (not a descendant of the cached head) is rescanned from scratch
    git(repo, "reset", "-q", "--hard", "HEAD~1")
    assert proofgit.Scan(str(repo), "main").pids() == p1
    open(cache, "w").write("{broken")
    assert proofgit.Scan(str(repo), "main").pids() == p1


def test_timing_line(wk, monkeypatch):
    monkeypatch.setenv("WK_TIMING", "1")
    r = wk("new", "timed")
    assert r.code == 0 and "wk timing:" in r.err and "fsync" in r.err and "lock" in r.err
    import os
    assert "_WK_TIMED" not in os.environ
