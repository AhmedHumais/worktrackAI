"""wk brief (AT21): the brief stays within budget and always names every governing decision."""
import pytest
from conftest import new

from worktrack.commands.brief import build
from worktrack.store import Store
from worktrack.util import tokens

BUDGETS = [60, 80, 120, 200, 400, 800, 1200, 2000, 4000]


@pytest.fixture
def world(wk, repo):
    par = new(wk, "Parent epic", "--group", "core/main", "--summary", "umbrella for the scheduler rework")
    a = new(wk, "Scheduler latency fix", "--group", "core/main", "--parent", par,
            "--summary", "reduce scheduler latency in the dispatch loop " * 3, "--when", "latency under 5 ms")
    kid = new(wk, "Child step", "--group", "core/main", "--parent", a)
    d_item = new(wk, "Use a ring buffer for the dispatch queue", "--kind", "decision")
    d_parent = new(wk, "Dispatch runs on one thread", "--kind", "decision")
    d_group = new(wk, "Scheduler owns its own timers", "--kind", "decision")
    d_lim = new(wk, "Dispatch latency must stay under 5 ms", "--kind", "limit")
    d_other = new(wk, "Unrelated gardening decision", "--kind", "decision")
    assert wk("link", a, "--related", d_item, "--role", "governs").code == 0
    assert wk("link", par, "--related", d_parent, "--role", "governs").code == 0
    assert wk("link", d_group, "--related", "group:core/main", "--role", "governs").code == 0
    assert wk("link", d_lim, "--related", a, "--role", "governs").code == 0
    return {"a": a, "kid": kid, "par": par, "d_item": d_item, "d_parent": d_parent, "d_group": d_group,
            "d_lim": d_lim, "d_other": d_other}


def governing_ids(r):
    return set(r["governing"])


def test_governing_set_covers_item_parent_group_and_limit(wk, world):
    st = Store.discover(str(wk.root))
    r = build(st, world["a"], budget=4000)
    assert {world["d_item"], world["d_parent"], world["d_group"], world["d_lim"]} <= governing_ids(r)
    assert world["d_other"] not in governing_ids(r)
    assert r["lines"][0].startswith("governing:")


def test_budget_never_exceeded_and_all_governing_named(wk, world):
    st = Store.discover(str(wk.root))
    for bud in BUDGETS:
        r = build(st, world["a"], budget=bud)
        text = "\n".join(r["lines"] + r["more"])
        assert r["used"] == tokens(text) and r["used"] <= bud, (bud, r["used"])
        block = "\n".join(ln for ln in r["lines"] if ln.startswith("governing"))
        head = r["lines"][:len(r["governing"]) + 1]
        for gid in (world["d_item"], world["d_parent"], world["d_group"]):
            assert gid in r["governing"]
            assert any(gid in ln for ln in head), (bud, gid, head)
        assert world["d_other"] not in text
        assert block


def test_tiny_budget_keeps_ids_and_drops_titles(wk, world):
    st = Store.discover(str(wk.root))
    r = build(st, world["a"], budget=60)
    assert set(r["governing"]) == {world["d_item"], world["d_parent"], world["d_group"], world["d_lim"]}
    assert world["d_group"] in "\n".join(r["lines"][:len(r["governing"]) + 1])
    assert "Scheduler owns its own timers" not in "\n".join(r["lines"])


def test_deterministic(wk, world):
    st = Store.discover(str(wk.root))
    for bud in (60, 400, 4000):
        assert build(st, world["a"], budget=bud) == build(st, world["a"], budget=bud)


def test_cli_json_and_text(wk, world):
    code, data = wk.j("brief", world["a"], "--budget", "400")
    assert code == 0 and data["ok"] is True
    assert data["id"] == world["a"] and data["budget"] == 400 and data["used"] <= 400
    assert set(data["governing"]) >= {world["d_item"], world["d_parent"], world["d_group"]}
    assert data["lines"][0].startswith("governing:")
    r = wk("brief", world["a"], "--budget", "60")
    assert r.code == 0 and world["d_group"] in r.out


def test_no_governing_and_unknown_item(wk, world):
    lone = new(wk, "Lonely task", "--group", "tools/x")
    code, data = wk.j("brief", lone, "--budget", "200")
    assert code == 0 and data["governing"] == [] and data["lines"][0] == "governing: none"
    code, _ = wk.j("brief", "tp-nope")
    assert code != 0
