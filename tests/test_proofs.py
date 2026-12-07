"""wk proofs: ancestry, patch-id equivalence (squash), reverts and regressed items (FORMAT 15.1)."""
from conftest import git, new


def _commit(repo, name, text="x"):
    (repo / name).write_text(text)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", f"add {name}")
    return git(repo, "rev-parse", "HEAD")


def _done(wk, i, sha):
    r = wk("close", i, "--reason", "done", "--proof", f"commit:{sha}")
    assert r.code == 0, r


def _feature(repo, name):
    git(repo, "checkout", "-q", "-b", name)
    sha = _commit(repo, f"{name}.txt", name)
    git(repo, "checkout", "-q", "main")
    return sha


def test_proof_on_main_ok(wk, repo):
    i = new(wk, "A")
    _done(wk, i, _commit(repo, "a.txt"))
    code, d = wk.j("proofs")
    assert code == 0 and d["findings"][0]["status"] == "ok" and not d["changes"]


def test_squash_equivalent_found_by_patch_id(wk, repo):
    i = new(wk, "A")
    sha = _feature(repo, "feat")
    _done(wk, i, sha)
    git(repo, "merge", "-q", "--squash", "feat")
    git(repo, "commit", "-q", "-m", "squashed feat")
    eq = git(repo, "rev-parse", "HEAD")
    code, d = wk.j("proofs")
    assert d["findings"][0]["status"] == "equivalent" and d["findings"][0]["by"] == eq
    code, d = wk.j("proofs", "--apply")
    assert d["changes"][0]["change"] == "proof-equivalent"
    assert eq in wk("show", i).out
    assert wk.j("proofs")[1]["findings"][0]["status"] == "ok"
    assert wk("fsck").code == 0


def test_unmerged_proof_is_a_problem_with_fix(wk, repo):
    i = new(wk, "A")
    _done(wk, i, _feature(repo, "feat"))
    code, d = wk.j("proofs")
    f = d["findings"][0]
    assert f["status"] == "unmerged" and f["code"] == "proof-not-merged" and f["fix"].startswith(f"wk reopen {i}")
    r = wk("check")
    assert "proof-not-merged" in r.out + r.err
    assert not d["changes"]


def test_revert_regresses_only_with_apply(wk, repo):
    i = new(wk, "A")
    sha = _commit(repo, "a.txt")
    _done(wk, i, sha)
    git(repo, "revert", "--no-edit", sha)
    rv = git(repo, "rev-parse", "HEAD")
    r = wk("proofs")
    assert "reverted by" in r.out and "dry-run" in r.out
    assert wk.j("show", i)[1]["state"] == "done"
    code, d = wk.j("proofs", "--apply")
    assert d["changes"] == [{"id": i, "change": "regressed", "why": f"reverted by {rv}"}]
    assert wk.j("show", i)[1]["state"] == "regressed"
    assert f"reverted by {rv}" in "".join(p.read_text() for p in wk.store.rglob("*.jsonl"))
    assert "REGRESSED" in (wk.store / "WORKLIST.md").read_text()
    code, d = wk.j("proofs", "--apply")  # idempotent: the item is no longer done
    assert d["findings"] == [] and d["changes"] == []
    assert wk("fsck").code == 0


def test_inverted_patch_id_revert_without_message(wk, repo):
    i = new(wk, "A")
    sha = _commit(repo, "a.txt")
    _done(wk, i, sha)
    git(repo, "rm", "-q", "a.txt")
    git(repo, "commit", "-q", "-m", "take it out again")
    code, d = wk.j("proofs")
    assert d["findings"][0]["status"] == "reverted"


def test_since_rechecks_old_items_only(wk, repo):
    i = new(wk, "A")
    _done(wk, i, _commit(repo, "a.txt"))
    assert wk.j("proofs", "--since", "90d")[1]["findings"] == []
    import os
    os.environ["WK_NOW"] = "2099-01-01T00:00:00Z"
    try:
        assert len(wk.j("proofs", "--since", "90d")[1]["findings"]) == 1
    finally:
        del os.environ["WK_NOW"]
