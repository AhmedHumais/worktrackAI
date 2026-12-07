"""Scoring: formulas and the safe expression, wk score, wk rerank, wk order --why, wk changes (FORMAT 15.7)."""
import json

import pytest

from conftest import new
from worktrack.commands.scoring import score
from worktrack.util import REFUSED, WkError

CFG = {"scoring": {"formula": "ice"}}


def row(**kw):
    base = {"id": "x", "value": "", "odds": "", "cost": "", "info": ""}
    base.update({k: str(v) for k, v in kw.items()})
    return base


def events(wk):
    return [json.loads(line) for p in (wk.store / "journal").rglob("*.jsonl") for line in p.read_text().splitlines()]


def test_builtin_formulas():
    r = row(value=4, odds=3, cost=2, info=5)
    assert score({"scoring": {"formula": "ice"}}, r) == 4 * 3 * (6 - 2)
    assert score({"scoring": {"formula": "rice"}}, r) == 4 * 3 * 5 / 2
    assert score({"scoring": {"formula": "wsjf"}}, r) == (4 + 5) / 2


def test_missing_field_counts_three_and_empty_row_has_no_score():
    r = row(odds=2, cost=1)  # value and info missing: 3 each
    assert score(CFG, r) == 3 * 2 * (6 - 1)
    assert score(CFG, row()) is None


def test_division_by_zero_gives_none():
    assert score({"scoring": {"formula": "rice"}}, row(value=3, odds=3, cost=0, info=3)) is None
    assert score({"scoring": {"formula": "value / (cost - 2)"}}, row(value=3, cost=2)) is None


def test_expression_formula():
    r = row(value=4, odds=3, cost=2, info=5)
    assert score({"scoring": {"formula": "value * odds - cost"}}, r) == 10
    assert score({"scoring": {"formula": "min(value, info) + max(cost, 1)"}}, r) == 6
    assert score({"scoring": {"formula": "-cost + (info - 1) / 2"}}, r) == -2 + 2


@pytest.mark.parametrize("expr", [
    "__import__('os').system('echo x')", "value.real", "open('x')", "value ** 2", "value if odds else cost",
    "lambda: 1", "value and odds", "value > odds", "[value]", "'abc'", "True + value", "unknown + 1",
    "min(value, key=odds)", "max()",
])
def test_unsafe_expression_refused(expr):
    with pytest.raises(WkError) as e:
        score({"scoring": {"formula": expr}}, row(value=1, odds=1, cost=1, info=1))
    assert e.value.code == REFUSED and e.value.fix


def test_score_command_journalled_with_why(wk):
    i = new(wk, "opt", "--option")
    code, d = wk.j("score", i, "--value", "4", "--odds", "3", "--cost", "2", "--info", "5",
                   "--mode", "exploit", "--why", "data from pilot")
    assert code == 0 and d["score"] == 4 * 3 * 4
    ev = [e for e in events(wk) if e.get("op") == "score"]
    assert ev and ev[-1]["why"] == "data from pilot" and ev[-1]["fields"]["value"] == "4"
    assert ev[-1]["fields"]["mode"] == "exploit"


def test_score_range_and_required_why(wk):
    i = new(wk, "opt", "--option")
    assert wk("score", i, "--value", "6", "--why", "x").code == 2
    assert wk("score", i, "--value", "3").code == 2  # --why required
    assert wk("score", i, "--why", "x").code == 2  # nothing to score


def test_score_unknown_id_not_found(wk):
    assert wk("score", "zzzz", "--value", "1", "--why", "x").code == 3


def test_rerank_suggest_and_apply(wk):
    a, b, c, d = new(wk, "A"), new(wk, "B"), new(wk, "C"), new(wk, "D")
    assert wk("score", a, "--value", "1", "--odds", "1", "--cost", "1", "--info", "1", "--why", "low").code == 0
    assert wk("score", b, "--value", "5", "--odds", "5", "--cost", "1", "--info", "5", "--why", "high").code == 0
    assert wk("score", c, "--value", "3", "--odds", "3", "--cost", "3", "--info", "3", "--why", "mid").code == 0
    # D stays unscored and keeps the last place
    code, s = wk.j("rerank", "--suggest")
    assert code == 0
    moves = {m["id"]: (m["old"], m["new"]) for m in s["moves"]}
    assert moves == {b: (2, 1), c: (3, 2), a: (1, 3)}
    assert wk("rerank", "--suggest").out.count("->") == 3  # suggest changes nothing
    assert [r["id"] for r in sorted(wk.j("ls")[1]["items"], key=lambda r: r["rank"])] == [a, b, c, d]

    assert wk("rerank", "--apply", "all").code == 2  # --why required
    code, applied = wk.j("rerank", "--apply", "all", "--why", "value first")
    assert code == 0 and len(applied["moved"]) == 3
    order = [r["id"] for r in sorted(wk.j("ls")[1]["items"], key=lambda r: r["rank"])]
    assert order == [b, c, a, d]
    moved = [e for e in events(wk) if e.get("op") == "order" and e.get("why") == "value first"]
    assert len(moved) == 3
    assert wk.j("rerank", "--suggest")[1]["moves"] == []


def test_order_requires_why(wk):
    a, b = new(wk, "A"), new(wk, "B")
    assert wk("order", a, "top").code == 2
    assert wk("order", a, "top", "--why", "first").code == 0
    ev = [e for e in events(wk) if e.get("op") == "order" and e.get("id") == a]
    assert ev[-1]["why"] == "first" and b


def test_changes_lists_state_change_with_why(wk):
    i = new(wk, "opt", "--option")
    assert wk("commit", i, "--why", "picked for Q3").code == 0
    code, d = wk.j("changes", "--since", "2000-01-01")
    assert code == 0
    hits = [c for c in d["changes"] if c["id"] == i and c["field"] == "state"]
    assert hits and hits[-1]["old"] == "option" and hits[-1]["new"] == "open" and hits[-1]["why"] == "picked for Q3"
    text = wk("changes", "--since", "2000-01-01", "--id", i).out
    assert "state: option -> open" in text and "why: picked for Q3" in text
    assert wk.j("changes", "--since", "2999-01-01")[1]["changes"] == []
