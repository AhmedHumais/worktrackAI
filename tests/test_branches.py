"""stale-resume check, `wk branches`, `wk trim`."""
from conftest import git, new

from worktrack.cmdutil import card_write
from worktrack.store import Store


def _codes(wk):
    return [(p["code"], p["id"]) for p in wk.j("check")[1]["problems"]]


def _claim_on_branch(wk, repo, monkeypatch, title, branch):
    i = new(wk, title)
    git(repo, "checkout", "-q", "-b", branch)
    monkeypatch.setenv("WK_NOW", "2020-01-01T10:00:00Z")
    assert wk("claim", i).code == 0
    assert wk("resume", i, "--set", "start; next step").code == 0
    monkeypatch.delenv("WK_NOW")
    return i


def test_stale_resume_flagged_and_cleared(wk, repo, monkeypatch):
    i = _claim_on_branch(wk, repo, monkeypatch, "work", "feat/a")
    (repo / "a.txt").write_text("x\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "more work")
    assert ("stale-resume", i) in _codes(wk)
    p = [p for p in wk.j("check")[1]["problems"] if p["code"] == "stale-resume"][0]
    assert p["fix"].startswith(f"wk resume {i} --set")
    assert wk("resume", i, "--set", "committed; next step").code == 0
    assert ("stale-resume", i) not in _codes(wk)


def test_no_branch_item_not_checked(wk, repo):
    i = new(wk, "plain")
    wk("claim", i)
    assert all(c != "stale-resume" for c, _ in _codes(wk))


def test_branches_lists_orphan_and_gone(wk, repo, monkeypatch):
    i = _claim_on_branch(wk, repo, monkeypatch, "work", "feat/a")
    git(repo, "checkout", "-q", "-b", "stray")
    (repo / "s.txt").write_text("s\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "stray")
    git(repo, "checkout", "-q", "main")
    git(repo, "branch", "-q", "merged-one")
    out = wk("branches").out
    assert "orphan stray" in out and "merged-one" not in out
    assert "merged-one" in wk("branches", "--all").out
    git(repo, "branch", "-q", "-D", "feat/a")
    d = wk.j("branches")[1]
    assert [g["id"] for g in d["gone"]] == [i]
    assert "wk park" in d["gone"][0]["fix"]
    assert "git branch -d merged-one" in wk("trim").out


def _closed_with_branch(wk, repo, monkeypatch):
    i = _claim_on_branch(wk, repo, monkeypatch, "done work", "feat/c")
    git(repo, "checkout", "-q", "main")
    wk("park", i, "--until", "date:2099-01-01", "--resume", "later")
    assert wk("close", i, "--reason", "dropped", "--why", "no").code == 0
    st = Store.discover()

    def fn(tx, card):
        card.fields["branch"] = "feat/c"
        card.fields["worktree"] = str(repo)
        return tx.put(card, op="note", log="legacy branch field")
    card_write(st, i, "note", fn)
    git(repo, "branch", "-q", "-D", "feat/c")
    return i


def test_trim_dry_run_changes_nothing_then_apply(wk, repo, monkeypatch):
    i = _closed_with_branch(wk, repo, monkeypatch)
    before = (wk.store / "journal").exists() and sorted(p.read_text() for p in (wk.store / "journal").rglob("*.jsonl"))
    out = wk("trim")
    assert out.code == 0 and f"would clear branch/worktree of closed {i}" in out.out
    after = sorted(p.read_text() for p in (wk.store / "journal").rglob("*.jsonl"))
    assert before == after
    assert wk.j("show", i)[1]["text"].count("feat/c") >= 1
    assert wk("trim", "--apply").code == 0
    assert "feat/c" not in wk.j("show", i)[1]["text"]
    ev = [l for p in (wk.store / "journal").rglob("*.jsonl") for l in p.read_text().splitlines() if '"op": "trim"' in l]
    assert ev and "branch gone" in ev[-1]
    assert wk("fsck").code == 0, wk("fsck").out


def test_trim_leaves_live_item_with_gone_branch(wk, repo, monkeypatch):
    i = _claim_on_branch(wk, repo, monkeypatch, "work", "feat/a")
    git(repo, "checkout", "-q", "main")
    git(repo, "branch", "-q", "-D", "feat/a")
    before = wk.j("show", i)[1]["text"]
    out = wk("trim", "--apply")
    assert f"live {i}: branch feat/a gone (unchanged)" in out.out and "fix:" in out.out
    assert wk.j("show", i)[1]["text"] == before
