"""wk context and the local map cache (docs/FORMAT.md 15.14): budgets, priority, determinism, backlinks."""
import json

import pytest
from conftest import new

from worktrack import index
from worktrack.commands.context import build
from worktrack.store import Store
from worktrack.util import tokens

BUDGETS = [50, 80, 120, 200, 400, 800, 1200, 2000]


def st_of(wk):
    return Store.discover(str(wk.root))


@pytest.fixture
def world(wk, repo):
    (repo / "src.txt").write_text("\n".join(f"line {i}" for i in range(1, 21)) + "\n")
    (repo / "lib").mkdir()
    (repo / "lib" / "a.txt").write_text("a\n")
    (repo / "other.txt").write_text("x\n")
    par = new(wk, "Parent epic", "--group", "core/main", "--summary", "umbrella for the scheduler rework")
    a = new(wk, "Scheduler latency fix", "--group", "core/main", "--parent", par,
            "--summary", "reduce scheduler latency in the dispatch loop", "--when", "latency under 5 ms")
    b = new(wk, "Blocker task", "--group", "core/main")
    c = new(wk, "Sibling work", "--group", "core/main")
    d = new(wk, "Other group item", "--group", "tools/x", "--summary", "unrelated gardening notes")
    kid = new(wk, "Child step", "--group", "core/main", "--parent", a)
    assert wk("block", a, "--by", b).code == 0
    assert wk("resume", a, "--set", "next: profile the dispatch loop\nthen fix it").code == 0
    assert wk("link", a, "--ref", "src.txt#L2-L4").code == 0
    assert wk("link", a, "--ref", "lib/a.txt").code == 0
    assert wk("link", a, "--related", d, "--role", "informs").code == 0
    assert wk("measure", "dispatch latency", "--targets", a, "--series", "lat", "--metric", "p99=4ms",
              "--verdict", "pass").code == 0
    return {"par": par, "a": a, "b": b, "c": c, "d": d, "kid": kid}


def test_budget_never_exceeded(wk, world):
    st = st_of(wk)
    for bud in BUDGETS:
        for kw in ({"target": world["a"]}, {"target": "group:core/main"}, {"topic": "scheduler latency"},
                   {"path": "src.txt"}, {}):
            r = build(st, budget=bud, **kw)
            assert r["used"] <= bud, (bud, kw, r)
            assert tokens("\n".join(r["lines"] + r["more"])) <= bud
    assert build(st, world["a"], budget=2000)["more"] == []


def test_priority_order(wk, world):
    r = build(st_of(wk), world["a"], budget=2000)
    L = r["lines"]

    def at(pred):
        return next(i for i, ln in enumerate(L) if pred(ln))
    ia = at(lambda s: s.startswith("## " + world["a"]))
    assert ia == 0 and any(ln.startswith("resume:") for ln in L)
    order = [at(lambda s: s.startswith("summary:")), at(lambda s: s.startswith("close-when:")), at(lambda s: "then fix it" in s),
             at(lambda s: s.startswith("- [") and world["b"] in s and "blocked-by" in s), at(lambda s: s.startswith("- [") and world["par"] in s and "parent" in s),
             at(lambda s: s.startswith("- ref src.txt:2")), at(lambda s: s.startswith("- [") and world["d"] in s and "informs" in s),
             at(lambda s: s.startswith("- [") and world["kid"] in s and "child" in s), at(lambda s: s.startswith("- evidence")),
             at(lambda s: s.startswith("- [") and world["c"] in s and "sibling" in s)]
    assert order == sorted(order) and len(set(order)) == len(order), "\n".join(L)
    assert any("lib/a.txt" in ln and "ok" in ln for ln in L)
    assert all(".md#L" in ln for ln in L if ln.startswith("- [") and not ln.startswith("- [ ]"))


def test_truncation_pointer(wk, world):
    r = build(st_of(wk), world["a"], budget=90)
    assert r["more"] and all(m.startswith("more: wk ") for m in r["more"])
    assert r["used"] <= 90
    full = build(st_of(wk), world["a"], budget=2000)
    assert len(r["lines"]) < len(full["lines"])


def test_deterministic_and_after_rebuild(wk, world):
    st = st_of(wk)
    one = build(st, world["a"], budget=700)
    two = build(st, world["a"], budget=700)
    assert one == two
    index.rebuild(st)
    assert build(st_of(wk), world["a"], budget=700) == one
    t1 = index.topic(st, "scheduler latency")
    index.rebuild(st)
    assert index.topic(st, "scheduler latency") == t1


def test_backlinks_are_inverse_of_forward(wk, world):
    data = index.load(st_of(wk))
    inv = {}
    for src, lst in data["forward"].items():
        for t, r in lst:
            inv.setdefault(t, []).append([src, r])
    assert {k: sorted(v) for k, v in inv.items()} == data["back"]
    st = st_of(wk)
    assert (world["kid"], "parent") in index.backlinks(st, world["a"])
    assert (world["a"], "blocked-by") not in index.backlinks(st, world["a"])
    assert (world["b"], "blocked-by") in [(t, r) for t, r in index.forward(st, world["a"])]
    assert (world["d"], "informs") in index.forward(st, world["a"])
    assert any(r == "targets" for _, r in index.backlinks(st, world["a"]))


def test_topic_finds_item_by_summary_words(wk, world):
    st = st_of(wk)
    hits = index.topic(st, "dispatch loop")
    assert hits and hits[0][0] == world["a"]
    assert index.topic(st, "gardening")[0][0] == world["d"]
    r = build(st, topic="gardening", budget=600)
    assert any(world["d"] in ln for ln in r["lines"])
    assert build(st, topic="zzzunknownword")["lines"] == []
    assert wk("context", "--topic", "gardening").out.count(world["d"]) >= 1


def test_path_lookup(wk, world):
    st = st_of(wk)
    assert index.items_for_path(st, "src.txt") == [world["a"]]
    assert index.items_for_path(st, "lib/a.txt") == [world["a"]]
    assert index.items_for_path(st, "other.txt") == []
    assert index.items_for_path(st, str(wk.root / "src.txt")) == [world["a"]]
    r = build(st, path="src.txt")
    assert len(r["lines"]) == 1 and world["a"] in r["lines"][0]
    assert build(st, path="other.txt")["lines"] == []


def test_stale_cache_rebuilt_after_card_change(wk, world):
    st = st_of(wk)
    assert index.topic(st, "quokka") == []
    assert wk("resume", world["c"], "--set", "next: feed the quokka").code == 0
    assert index.topic(st_of(wk), "quokka")[0][0] == world["c"]


def test_fsck_rebuilds_index(wk, world):
    p = wk.store / ".index" / "map.json"
    wk("context", world["a"])
    assert p.exists()
    p.unlink()
    assert wk("fsck").code in (0, 6)
    assert json.loads(p.read_text())["n"] >= 6
    p.write_text("not json")
    wk("fsck")
    assert json.loads(p.read_text())["v"] == index.VERSION


def test_cli_modes_and_errors(wk, world):
    r = wk("context", world["a"], "--budget", "300")
    assert r.code == 0 and world["a"] in r.out
    code, d = wk.j("context", "group:core/main", "--budget", "300")
    assert code == 0 and d["target"] == "group:core/main" and d["used"] <= 300
    r = wk("context")
    assert r.code == 0 and "Areas" in r.out
    assert wk("context", "nope-1").code != 0
    assert wk("context", world["a"], "--topic", "x").code != 0


def test_item_shows_whole_summary_close_when_and_resume_first(wk, repo):
    """An imported item carries its substance in a multi-line Summary: all of it comes right after the head."""
    long = "\n".join(f"summary line {i} about the import mapping" for i in range(1, 6))
    a = new(wk, "Truncated imported tit", "--group", "core/main", "--summary", long, "--when", "rows mapped")
    assert wk("resume", a, "--set", "next: map the remaining rows").code == 0
    for i in range(20):
        new(wk, f"Sibling {i}", "--group", "core/main")
    out = build(st_of(wk), a, budget=300)
    text = "\n".join(out["lines"])
    assert all(f"summary line {i} " in text for i in range(1, 6))
    assert "close-when: 0/1 proven" in text and "next: map the remaining rows" in text
    head = out["lines"].index("summary:")
    assert head <= 2 and out["lines"].index("resume:") < next(i for i, ln in enumerate(out["lines"]) if "sibling" in ln
                                                                 ) if any("sibling" in ln for ln in out["lines"]) else True
    assert out["used"] <= 300


def test_siblings_capped_nearest_by_rank_rest_behind_more(wk, repo):
    ids = [new(wk, f"Item {i}", "--group", "core/main") for i in range(16)]
    mid = ids[8]
    out = build(st_of(wk), mid, budget=5000)
    sib = [ln for ln in out["lines"] if " sibling " in ln]
    assert len(sib) == 5
    near = {ids[i] for i in (6, 7, 9, 10)}
    assert sum(any(n in ln for ln in sib) for n in near) == 4
    assert "more: wk ls --group core/main" in out["more"]
