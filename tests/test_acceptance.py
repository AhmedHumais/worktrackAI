"""Acceptance tests ported for phase 1 (see docs/DESIGN.md, 'Acceptance tests')."""
import multiprocessing
import os
import re
import subprocess
import time

import pytest

from conftest import git, new
from worktrack import ids


# AT2: a status view cannot claim things that are not there: `wk check` flags claims whose refs are
# missing, claims with no recent event, and parked cards without a resurface trigger.
def test_at2_check_flags_missing_ref_and_stale(wk, repo, monkeypatch):
    git(repo, "checkout", "-q", "-b", "feat/doomed")
    i = new(wk, "Claimed on a branch")
    monkeypatch.setenv("WK_NOW", "2030-01-01T08:00:00Z")
    assert wk("claim", i).code == 0
    _, d = wk.j("show", i, "-l", "2")
    assert "branch: feat/doomed" in d["text"]
    git(repo, "checkout", "-q", "main")
    git(repo, "branch", "-q", "-D", "feat/doomed")
    code, d = wk.j("check")
    assert code == 6
    kinds = {(p["code"], p["id"]) for p in d["problems"]}
    assert ("ref-missing", i) in kinds
    monkeypatch.setenv("WK_NOW", "2030-01-01T20:00:00Z")  # 12 h later, no event
    code, d = wk.j("check")
    assert ("stale-claim", i) in {(p["code"], p["id"]) for p in d["problems"]}
    _, now = wk.j("now")
    assert now["stale"][0]["id"] == i  # stale work is listed first
    assert all(p["fix"] for p in d["problems"])


def test_at2_parked_without_trigger_is_stale(wk):
    i = new(wk, "Parked by hand")
    from worktrack.store import Store
    st = Store.discover()
    with st.write([st.group_of(i)], op="test-hack") as tx:
        card = tx.card(i)
        card.fields["state"] = "parked"
        card.sections["Resume"] = "next: do X"
        tx.put(card, event={"why": "simulate an imported parked card"})
    code, d = wk.j("check")
    assert ("parked-no-trigger", i) in {(p["code"], p["id"]) for p in d["problems"]}


# AT9: ids made in parallel by separate writers never collide; a forced collision lengthens the id.
def _make_ids(n):
    return [ids.new_id("tp", set()) for _ in range(n)]


def test_at9_parallel_ids_unique():
    with multiprocessing.get_context("spawn").Pool(4) as pool:
        out = [i for chunk in pool.map(_make_ids, [500] * 4) for i in chunk]
    assert len(out) == len(set(out)) == 2000
    assert all(re.fullmatch(r"tp-[0-9a-z]{6,}", i) for i in out)


def test_at9_collision_extends(monkeypatch):
    seq = iter(["01J0000000AAAAAAAAAAAAAAAA", "01J0000000BBBBBBBBBBAAAAAA"])
    monkeypatch.setattr(ids, "ulid", lambda: next(seq))
    first = ids.new_id("tp", set())
    second = ids.new_id("tp", {first})
    assert first != second and len(second) > len(first)


def test_at9_parallel_new_via_cli(wk):
    procs = [wk.proc("new", f"parallel {n}", "--json") for n in range(6)]
    outs = [p.communicate(timeout=60) for p in procs]
    assert all(p.returncode == 0 for p in procs), outs
    _, d = wk.j("ls")
    assert len({x["id"] for x in d["items"]}) == 6
    assert wk("fsck").code == 0


# AT11 (typed proof): a close as done is refused without a proof; free text is accepted only as
# `unverified` and shown as such; typed proofs are checked.
def test_at11_close_needs_typed_proof(wk, repo):
    i = new(wk, "Needs proof", "--when", "feature works")
    r = wk("close", i, "--reason", "done")
    assert r.code == 5 and "fix: wk close" in r.err
    r = wk("close", i, "--reason", "done", "--proof", "commit:deadbeef")
    assert r.code == 5  # commit does not exist
    r = wk("close", i, "--reason", "done", "--proof", "unverified:I tested it")
    assert r.code == 5 and "wk prove" in r.err  # open close-when criterion
    sha = git(repo, "rev-parse", "HEAD")
    assert wk("prove", i, "1", f"commit:{sha[:10]}").code == 0
    assert wk("close", i, "--reason", "done", "--proof", "unverified:I tested it").code == 0
    _, d = wk.j("show", i, "-l", "2")
    assert "unverified" in d["text"] and d["state"] == "done"
    assert f"commit:{sha}" in wk.j("show", i, "--full")[1]["text"]  # resolved to the full hash (Close when is archived)
    j = new(wk, "Test proof")
    res = repo / "results.xml"
    res.write_text("<ok/>")
    assert wk("close", j, "--reason", "done", "--proof", f"test:{res}").code == 0
    assert "test:sha256:" in wk.j("show", j, "-l", "2")[1]["text"]
    k = new(wk, "Dup")
    assert wk("close", k, "--reason", "duplicate").code == 5  # needs --by
    assert wk("close", k, "--reason", "duplicate", "--by", j).code == 0


def test_at11_reason_vocabulary(wk):
    i = new(wk, "Vocab")
    r = wk("close", i, "--reason", "whatever")
    assert r.code == 5 and "done" in r.err and "dropped" in r.err


# AT17 (one machine): two sessions claim one item; one wins. A crashed lock holder is taken over
# (logged). After the lease, a takeover is allowed, logged, and the newcomer gets the Resume.
def test_at17_concurrent_claim_one_wins(wk):
    i = new(wk, "Contended")
    ps = [wk.proc("claim", i, "--json", env={"WK_AGENT": f"a{n}", "WK_SESSION": f"s{n}"}) for n in range(4)]
    res = [(p.wait(timeout=60), p.stdout.read()) for p in ps]
    codes = sorted(c for c, _ in res)
    assert codes == [0, 4, 4, 4], res
    _, d = wk.j("show", i, "-l", "2")
    assert d["state"] == "active"


def test_at17_stale_lock_takeover_logged(wk):
    i = new(wk, "Locked")
    from worktrack.store import Store
    st = Store.discover()
    lock = st.lock_path(st.group_of(i))
    # a lock left by a dead process on this host
    lock.write_text('{"pid": 999999, "host": "%s", "time": "2020-01-01T00:00:00Z", "writer": "x"}'
                    % __import__("socket").gethostname())
    assert wk("note", i, "after crash").code == 0
    assert not lock.exists()
    ev = [l for p in (wk.store / "journal").rglob("*.jsonl") for l in p.read_text().splitlines()]
    assert any('"lock-takeover"' in l for l in ev)


def test_at17_lease_takeover(wk, monkeypatch):
    i = new(wk, "Leased")
    monkeypatch.setenv("WK_NOW", "2030-01-01T08:00:00Z")
    assert wk("claim", i, "--lease", "2h").code == 0
    assert wk("resume", i, "--set", "step 3 of 5: run the parser tests").code == 0
    monkeypatch.setenv("WK_AGENT", "agent2")
    monkeypatch.setenv("WK_NOW", "2030-01-01T09:00:00Z")
    r = wk("claim", i)
    assert r.code == 4 and "lease" in r.err
    monkeypatch.setenv("WK_NOW", "2030-01-01T10:30:00Z")
    r = wk("claim", i)
    assert r.code == 4 and "--takeover" in r.err  # never silent, even after the lease
    code, d = wk.j("claim", i, "--takeover", "--why", "agent1 crashed")
    assert code == 0 and "step 3 of 5" in d["resume"]
    assert d["displaced"]["agent"] == "agent1"
    _, s = wk.j("show", i, "-l", "2")
    assert "agent2" in s["text"] and "takeover" in s["text"]


# AT19 (trailer parsing): squash-merged and cherry-picked work is found by its `Work:` trailer.
def test_at19_trailer_proof_survives_squash_and_cherry_pick(wk, repo):
    a = new(wk, "Squashed work")
    b = new(wk, "Picked work")
    git(repo, "checkout", "-q", "-b", "feat/a")
    (repo / "a.txt").write_text("a\n")
    git(repo, "add", "a.txt")
    git(repo, "commit", "-q", "-m", f"feat: a part 1\n\nWork: {a}")
    (repo / "a.txt").write_text("a2\n")
    git(repo, "commit", "-q", "-am", f"feat: a part 2\n\nWork: {a}")
    git(repo, "checkout", "-q", "-b", "feat/b", "main")
    (repo / "b.txt").write_text("b\n")
    git(repo, "add", "b.txt")
    git(repo, "commit", "-q", "-m", f"fix: b\n\nSome text.\n\nWork: {b}\nRefs: 12")
    git(repo, "checkout", "-q", "main")
    git(repo, "merge", "-q", "--squash", "feat/a")
    git(repo, "commit", "-q", "-m", f"feat: a (squashed)\n\nWork: {a}")
    git(repo, "cherry-pick", "feat/b")
    git(repo, "branch", "-q", "-D", "feat/a")
    git(repo, "branch", "-q", "-D", "feat/b")
    _, t = wk.j("trailers", "main")
    assert {x["id"] for x in t["commits"]} >= {a, b}
    for i in (a, b):
        code, d = wk.j("close", i, "--reason", "done", "--proof", "trailer:main")
        assert code == 0, d
        txt = wk.j("show", i, "-l", "2")[1]["text"]
        assert re.search(r"commit:[0-9a-f]{40} via trailer", txt)
    c = new(wk, "Never committed")
    r = wk("close", c, "--reason", "done", "--proof", "trailer:main")
    assert r.code == 5 and "Work: " + c in r.err


# AT20: a parked task is resumed by a fresh agent from `wk resume` alone, within the L2 budget.
def test_at20_resume_from_card_alone(wk, repo, monkeypatch):
    epic = new(wk, "Faster startup", "--kind", "epic", "--group", "perf/startup")
    i = new(wk, "Cache the config parse", "--group", "perf/startup", "--parent", epic,
            "--summary", "Startup spends 40% in config parsing; cache the parsed result.",
            "--when", "startup under 200 ms on the sample project")
    git(repo, "checkout", "-q", "-b", f"feat/{i}-cache")
    assert wk("claim", i).code == 0
    wk("note", i, "measured 410 ms; parse is 160 ms")
    r = wk("park", i, "--until", "date:2030-02-01")
    assert r.code == 5 and "--resume" in r.err  # Resume required
    r = wk("park", i, "--resume", "Next: add cache invalidation on mtime in loader.load(); then re-measure.")
    assert r.code == 5 and "--until" in r.err  # trigger required
    assert wk("park", i, "--resume", "Next: add cache invalidation on mtime in loader.load(); then re-measure.",
              "--until", "date:2030-02-01").code == 0
    code, d = wk.j("resume", i)
    assert code == 0
    out = d["text"]
    assert "Next: add cache invalidation on mtime" in out
    assert "Faster startup" in out  # ancestors, one line each
    assert f"feat/{i}-cache" in out  # live git state
    assert "measured 410 ms" in out  # recent events
    assert len(d["card"]) / 4 <= 1500 and len(out) / 4 <= 2000


# AT22 (flag-only): closing 500 items shrinks WORKLIST.md; every closed card is still found.
def test_at22_close_500(wk):
    cfg = wk.store / "config.toml"
    cfg.write_text(cfg.read_text().replace("autocommit = true", "autocommit = false")
                   .replace("queue_lines = 100", "queue_lines = 1000"))
    made = [new(wk, f"bulk item {n:03d} widget", "--group", f"bulk/g{n % 5}") for n in range(500)]
    lines0 = len((wk.store / "WORKLIST.md").read_text().splitlines())
    for i in made:
        assert wk("close", i, "--reason", "dropped", "--why", "bulk test").code == 0
    lines1 = len((wk.store / "WORKLIST.md").read_text().splitlines())
    assert lines1 < lines0 - 490
    for i in made[::50]:
        _, d = wk.j("find", i)
        assert d["hits"] and d["hits"][0]["id"] == i and d["hits"][0]["state"] == "dropped"
        assert wk.j("show", i)[1]["state"] == "dropped"
    _, d = wk.j("find", "widget", "--live")
    assert d["hits"] == []
    t = time.perf_counter()
    _, d = wk.j("find", "item 499 widget")
    assert time.perf_counter() - t < 0.5 and d["hits"][0]["id"] == made[499]


# AT24: a hand edit of a structured line is refused; a hand edit of Summary is absorbed as a note event.
def test_at24_hand_edits(wk):
    i = new(wk, "Hand edited", "--summary", "original summary")
    f = wk.store / "groups" / "inbox.md"
    f.write_text(f.read_text().replace("original summary", "better summary, edited by hand"))
    _, d = wk.j("show", i, "-l", "2")  # next command absorbs it
    assert "better summary" in d["text"]
    ev = [l for p in (wk.store / "journal").rglob("*.jsonl") for l in p.read_text().splitlines()]
    assert any('"absorb"' in l and "Summary" in l for l in ev)
    assert wk("check").code == 0
    f.write_text(f.read_text().replace("state: open", "state: done"))
    code, d = wk.j("check")
    assert code == 6 and d["problems"][0]["code"] == "hand-edit-structured"
    assert "wk " in d["problems"][0]["fix"]
    r = wk("note", i, "x")
    assert r.code == 5 and "fix:" in r.err
    assert wk("fsck", "--repair").code == 0
    assert wk.j("show", i)[1]["state"] == "open"
    assert wk("check").code == 0
