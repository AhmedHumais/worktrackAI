"""The worklist (WORKLIST.md): ACTIVE by lane, QUEUE, BLOCKED / PARKED, INTEGRATION QUEUE; lanes with
WIP limits; one active item = one git worktree = one branch = one owner."""
import json

from conftest import git, new


def sections(wk):
    text = (wk.store / "WORKLIST.md").read_text()
    out, cur = {}, None
    for ln in text.splitlines():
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
    assert wk("order", c, "top").code == 0
    assert wk("order", a, "--after", b).code == 0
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
    assert s["INTEGRATION QUEUE"][0].startswith(f"1. feat/ship · {i} ") and "ready no · waits-on gate" in s["INTEGRATION QUEUE"][0]
    assert s["ACTIVE"] == []
    _, d = wk.j("queue")
    assert d["items"][0]["id"] == i and d["items"][0]["ready"] is False
    wk("submit", i, "--waits-on", "none")
    assert wk.j("queue")[1]["items"][0]["ready"] is True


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
