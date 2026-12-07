"""The worklist (WORKLIST.md): ACTIVE by lane, QUEUE, BLOCKED / PARKED, INTEGRATION QUEUE; lanes with
WIP limits; one active item = one git worktree = one branch = one owner."""
import json
import re

from conftest import git, new

LINK = re.compile(r"\[([^\]]+)\]\([^)]*\)")  # an id as a card link (FORMAT 15.14) -> the bare id


def sections(wk):
    text = (wk.store / "WORKLIST.md").read_text()
    out, cur = {}, None
    for ln in (LINK.sub(r"\1", x) for x in text.splitlines()):
        if ln.startswith("## "):
            cur = ln[3:]
            out[cur] = []
        elif cur and ln.strip():
            out[cur].append(ln)
    return out


def worktree(repo, name, branch):
    path = repo.parent / name
    git(repo, "worktree", "add", "-q", "-b", branch, str(path))
    return path


def test_four_sections_and_closed_leave(wk):
    a = new(wk, "Queued A")
    b = new(wk, "Queued B")
    s = sections(wk)
    assert list(s) == ["ACTIVE", "QUEUE", "BLOCKED / PARKED", "INTEGRATION QUEUE"]
    assert s["QUEUE"][0].startswith(f"1. {a} ") and s["QUEUE"][1].startswith(f"2. {b} ")
    wk("close", a, "--reason", "dropped", "--why", "not needed")
    assert not any(a in ln for v in sections(wk).values() for ln in v)


def test_claim_shows_lane_worktree_branch_owner_next(wk, repo, monkeypatch):
    i = new(wk, "Lane work")
    wt = worktree(repo, "wt-a", "feat/lane-work")
    monkeypatch.chdir(wt)
    assert wk("claim", i, "--lane", "alpha").code == 0
    wk("resume", i, "--set", "run the parser tests next")
    s = sections(wk)
    assert s["ACTIVE"][0] == "### lane alpha (1/1)"
    line = s["ACTIVE"][1]
    for part in ["alpha", i, "Lane work", str(wt), "feat/lane-work", "agent1@", "next: run the parser tests next"]:
        assert part in line, (part, line)
    _, d = wk.j("show", i, "-l", "2")
    assert "lane: alpha" in d["text"] and f"worktree: {wt}" in d["text"] and "active: " in d["text"]


def test_wip_limit_and_park_to_switch(wk, repo, monkeypatch):
    a = new(wk, "First")
    b = new(wk, "Second")
    monkeypatch.chdir(worktree(repo, "wt-a", "feat/first"))
    assert wk("claim", a, "--lane", "alpha").code == 0
    monkeypatch.chdir(worktree(repo, "wt-b", "feat/second"))
    r = wk("claim", b, "--lane", "alpha")
    assert r.code == 5 and "WIP limit" in r.err and f"wk park {a}" in r.err
    assert wk("park", a, "--reason", "switch to urgent", "--resume", "next: finish X", "--until", "event:urgent done").code == 0
    assert wk("claim", b, "--lane", "alpha").code == 0
    parked = sections(wk)["BLOCKED / PARKED"]
    assert any(a in ln and "switch to urgent" in ln and f"wk resume {a}" in ln for ln in parked)
    cfg = wk.store / "config.toml"
    cfg.write_text(cfg.read_text().replace("default_wip = 1", "default_wip = 1\nbeta = 2"))
    _, d = wk.j("lanes")
    assert {x["lane"]: (len(x["active"]), x["limit"]) for x in d["lanes"]} == {"alpha": (1, 1)}


def test_one_active_item_per_worktree(wk):
    a = new(wk, "A")
    b = new(wk, "B")
    assert wk("claim", a, "--lane", "alpha").code == 0
    r = wk("claim", b, "--lane", "beta")
    assert r.code == 4 and "one active item = one worktree" in r.err


def test_blocked_by_cannot_be_claimed(wk):
    dep = new(wk, "Dependency")
    i = new(wk, "Depends")
    assert wk("park", i, "--blocked-by", dep, "--resume", "waits for the dependency").code == 0
    r = wk("claim", i)
    assert r.code == 5 and dep in r.err
    assert any("blocked-by " + dep in ln for ln in sections(wk)["BLOCKED / PARKED"])
    wk("close", dep, "--reason", "dropped", "--why", "x")
    assert wk("claim", i).code == 0


def test_alloc_order_reassign_journalled(wk):
    a, b, c = new(wk, "A"), new(wk, "B"), new(wk, "C")
    assert wk("alloc", b, "--lane", "beta").code == 0
    assert wk("order", c, "top", "--why", "urgent").code == 0
    assert wk("order", a, "--after", b, "--why", "follows b").code == 0
    q = [ln.split(" · ")[0].split(". ")[1] for ln in sections(wk)["QUEUE"]]
    assert q == [c, b, a]
    assert "lane beta" in sections(wk)["QUEUE"][1]
    assert wk("reassign", b, "--lane", "gamma", "--why", "beta is busy").code == 0
    ev = [json.loads(l) for p in (wk.store / "journal").rglob("*.jsonl") for l in p.read_text().splitlines()]
    ops = [e["op"] for e in ev if e.get("id") in (a, b, c)]
    assert ops.count("order") == 2 and "alloc" in ops and "reassign" in ops
    assert wk("order", c).code == 2


def test_integration_queue(wk, repo, monkeypatch):
    i = new(wk, "Ship it")
    monkeypatch.chdir(worktree(repo, "wt-s", "feat/ship"))
    wk("claim", i, "--lane", "alpha")
    assert wk("submit", i, "--waits-on", "gate").code == 0
    s = sections(wk)
    assert s["INTEGRATION QUEUE"][0].startswith(f"1. feat/ship · {i} ") and "waits-on gate" in s["INTEGRATION QUEUE"][0]
    assert s["ACTIVE"] == []
    _, d = wk.j("queue")
    assert d["items"][0]["id"] == i and d["items"][0]["ready"] is False
    assert d["items"][0]["why"] == ["waits on gate", "not pushed"]  # readiness is defined and explained
    wk("submit", i, "--waits-on", "none")
    assert wk.j("queue")[1]["items"][0]["why"] == ["not pushed"]


def test_check_orphan_worktree_and_stale_lease(wk, repo, monkeypatch):
    wt = worktree(repo, "wt-x", "feat/orphan")
    code, d = wk.j("check")
    assert code == 6 and any(p["code"] == "orphan-worktree" and str(wt) in p["msg"] for p in d["problems"])
    i = new(wk, "Leased")
    monkeypatch.chdir(wt)
    monkeypatch.setenv("WK_NOW", "2030-01-01T08:00:00Z")
    wk("claim", i, "--lane", "alpha", "--lease", "1h")
    code, d = wk.j("check")
    assert not any(p["code"] == "orphan-worktree" for p in d["problems"])
    monkeypatch.setenv("WK_NOW", "2030-01-01T09:30:00Z")
    _, d = wk.j("check")
    assert any(p["code"] == "lease-expired" and p["id"] == i for p in d["problems"])
    assert "LEASE ENDED" in wk("list").out


def test_list_is_default_view_and_lane_filter(wk, repo, monkeypatch):
    i = new(wk, "Listed")
    r = wk()
    assert r.code == 0 and "## QUEUE" in r.out and i in r.out
    _, d = wk.j("list")
    assert [x["id"] for x in d["queue"]] == [i]


def test_legacy_works_md_migrates(wk):
    new(wk, "x")
    (wk.store / "WORKS.md").write_text("# old\n")
    code, d = wk.j("fsck")
    assert code == 6 and any(p["code"] == "legacy-worklist" for p in d["problems"])
    assert wk("fsck", "--repair").code == 0
    assert not (wk.store / "WORKS.md").exists() and (wk.store / "WORKLIST.md").exists()


def test_close_done_of_queued_item_needs_merge(wk, repo, monkeypatch):
    i = new(wk, "Queued work")
    wt = worktree(repo, "wt-q", "feat/q")
    monkeypatch.chdir(wt)
    (wt / "q.txt").write_text("q\n")
    git(wt, "add", "q.txt")
    git(wt, "commit", "-q", "-m", "feat: q")
    sha = git(wt, "rev-parse", "HEAD")
    wk("claim", i, "--lane", "alpha")
    wk("submit", i, "--waits-on", "owner-word")
    r = wk("close", i, "--reason", "done", "--proof", f"commit:{sha}")
    assert r.code == 5 and f"wk merged {i}" in r.err  # not merged: stays in the queue
    assert any(i in ln for ln in sections(wk)["INTEGRATION QUEUE"])
    r = wk("merged", i)
    assert r.code == 5 and "not merged" in r.err
    git(repo, "merge", "-q", "--ff-only", "feat/q")
    assert wk("merged", i).code == 0
    assert wk.j("show", i)[1]["state"] == "done"
    assert sections(wk)["INTEGRATION QUEUE"] == []


def test_close_unmerged_override_is_journalled(wk, repo, monkeypatch):
    i = new(wk, "Override")
    monkeypatch.chdir(worktree(repo, "wt-o", "feat/o"))
    wk("claim", i, "--lane", "alpha")
    wk("submit", i)
    sha = git(repo, "rev-parse", "feat/o")
    assert wk("close", i, "--reason", "done", "--proof", "unverified:manual", "--unmerged").code == 5  # needs --why
    assert wk("close", i, "--reason", "done", "--proof", "unverified:manual", "--unmerged", "--why", "shipped elsewhere").code == 0
    ev = [json.loads(l) for p in (wk.store / "journal").rglob("*.jsonl") for l in p.read_text().splitlines()]
    assert any(e.get("override") == "unmerged" and e["id"] == i for e in ev)


def test_parked_blocked_and_queued_worktrees_are_not_orphans(wk, repo, monkeypatch):
    a, b, c = new(wk, "Parked"), new(wk, "Queued"), new(wk, "Blocked")
    for item, name in ((a, "wt-p"), (b, "wt-i"), (c, "wt-b")):
        monkeypatch.chdir(worktree(repo, name, f"feat/{name}"))
        wk("claim", item, "--lane", name)
    monkeypatch.chdir(repo.parent / "wt-p")
    wk("park", a, "--resume", "next", "--until", "date:2030-01-01")
    monkeypatch.chdir(repo.parent / "wt-i")
    wk("submit", b, "--waits-on", "review")
    monkeypatch.chdir(repo.parent / "wt-b")
    wk("park", c, "--blocked-by", a, "--resume", "waits for a")
    _, d = wk.j("check")
    assert not any(p["code"] == "orphan-worktree" for p in d["problems"]), d


def test_reassign_active_needs_resume_and_keeps_prev_worktree(wk, repo, monkeypatch):
    i = new(wk, "In progress")
    wt = worktree(repo, "wt-r", "feat/r")
    monkeypatch.chdir(wt)
    wk("claim", i, "--lane", "alpha")
    r = wk("reassign", i, "--lane", "beta", "--why", "alpha overloaded")
    assert r.code == 5 and "--resume" in r.err
    assert wk("reassign", i, "--lane", "beta", "--why", "alpha overloaded", "--resume", "next: step 4").code == 0
    _, d = wk.j("show", i, "-l", "2")
    assert f"prev-worktree: {wt} @ feat/r" in d["text"] and "next: step 4" in d["text"]
    assert f"was in {wt} @ feat/r" in sections(wk)["QUEUE"][0]
    _, d = wk.j("check")
    assert not any(p["code"] == "orphan-worktree" for p in d["problems"])


def test_block_unclaimed_items_without_resume(wk):
    dep = new(wk, "Dependency")
    code, d = wk.j("new", "Later", "--blocked-by", dep)
    assert code == 0
    later = d["id"]
    assert wk.j("show", later)[1]["state"] == "blocked"
    other = new(wk, "Other")
    assert wk("block", other, "--by", dep, "--reason", "needs the dependency").code == 0
    assert any(other in ln and "needs the dependency" in ln for ln in sections(wk)["BLOCKED / PARKED"])
    assert wk("claim", other).code == 5
    x = new(wk, "Unclaimed park")
    r = wk("park", x, "--until", "date:2030-01-01")
    assert r.code == 5 and "since the claim" not in r.err


def test_worklist_timestamps_carry_zone_and_lease_seconds(wk, repo, monkeypatch):
    i = new(wk, "Zoned")
    monkeypatch.chdir(worktree(repo, "wt-z", "feat/z"))
    assert wk("claim", i, "--lane", "alpha", "--lease", "30s").code == 0
    line = sections(wk)["ACTIVE"][1]
    import re
    assert re.search(r"since \d\d-\d\dT\d\d:\d\dZ / last \d\d-\d\dT\d\d:\d\dZ", line), line
