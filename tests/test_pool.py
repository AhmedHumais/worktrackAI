"""Pool commands: wk idea, wk commit, wk pool; options and shelved items stay out of the queue."""
from conftest import new


def test_idea_creates_option_with_abstract(wk):
    code, d = wk.j("idea", "try a thing", "--abstract", "why it might work")
    assert code == 0
    out = wk("show", d["id"], "-l", "2").out
    assert "option" in out and "why it might work" in out and "idea" in out


def test_claim_refuses_pool_items(wk):
    i = new(wk, "x", "--option")
    r = wk("claim", i)
    assert r.code == 5 and f"wk commit {i}" in r.err


def test_commit_makes_open_with_bottom_rank(wk):
    i = new(wk, "opt", "--option")
    w = new(wk, "work")
    code, d = wk.j("commit", i, "--lane", "L", "--why", "picked")
    assert code == 0 and d["state"] == "open"
    rows = {r["id"]: r for r in wk.j("ls")[1]["items"]}
    assert rows[i]["rank"] > rows[w]["rank"]
    assert wk("claim", i).code == 0
    assert wk("commit", i).code == 5  # active now


def test_shelve_option_and_commit_back(wk):
    i = new(wk, "opt", "--option")
    r = wk("park", i, "--until", "date:2099-01-01")
    assert r.code == 5 and "--caveats" in r.err
    assert wk("park", i, "--caveats", "no data yet").code == 5  # no trigger
    code, d = wk.j("park", i, "--until", "date:2099-01-01", "--caveats", "no data yet")
    assert code == 0 and d["state"] == "shelved"
    assert "no data yet" in wk("show", i, "-l", "2").out
    assert wk("claim", i).code == 5
    assert wk("commit", i).code == 0
    assert wk.j("ls", "--state", "open")[1]["items"][0]["id"] == i


def test_park_with_existing_caveats_needs_no_flag(wk):
    code, d = wk.j("idea", "i")
    i = d["id"]
    assert wk("park", i, "--until", "date:2099-01-01", "--caveats", "first").code == 0
    assert wk("commit", i).code == 0
    # back in the pool is via reopen (other helper); here just check an ordinary park sets `parked`
    assert wk("claim", i).code == 0
    assert wk("park", i, "--resume", "r", "--until", "date:2099-01-01").code == 0
    assert "parked:" in wk("show", i, "-l", "2").out


def test_pool_listing_and_exclusion(wk):
    a = new(wk, "alpha", "--option")
    b = new(wk, "beta", "--option")
    w = new(wk, "real work")
    wk("park", b, "--until", "date:2099-01-01", "--caveats", "later")
    out = wk("pool").out
    assert a in out and b not in out
    out = wk("pool", "--all").out
    assert a in out and b in out and "shelved until" in out
    assert wk("pool", "--kind", "work").out.count("\n") == 1  # alpha only? kind work options
    worklist = (wk.store / "WORKLIST.md").read_text()
    assert w in worklist and a not in worklist and b not in worklist
    now = wk("now").out
    assert a not in now and b not in now
    items = wk.j("pool")[1]["items"]
    assert [x["id"] for x in items] == [a]


def test_now_counts_exclude_pool_items(wk):
    new(wk, "real work")
    base = wk.j("now", "--json")[1]["counts"]
    assert base["live"] == 1 and base.get("option", 0) == 0 and base["pool"] == 0
    i = new(wk, "opt", "--option")
    wk("park", i, "--until", "date:2099-01-01", "--caveats", "later")  # now shelved: still pool
    new(wk, "another option", "--option")
    counts = wk.j("now", "--json")[1]["counts"]
    assert counts["live"] == 1  # options and shelved items are not live work
    assert counts["pool"] == 2  # one shelved, one option
    assert "option" not in counts and "shelved" not in counts
    text = wk("now").out
    assert "live 1" in text and "pool 2" in text
