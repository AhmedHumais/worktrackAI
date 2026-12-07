import datetime as dt

from conftest import new
from worktrack import cmdutil


def hyp(wk, title="h1", *args):
    return new(wk, title, "-k", "hypothesis", *args)


def test_init_profile(repo, capsys):
    from conftest import Wk
    w = Wk(repo, capsys)
    assert w("init", "--prefix", "tp", "--profile", "software").code == 0
    assert w("new", "x", "-k", "hypothesis").code != 0
    assert w("new", "x", "-k", "bug").code == 0


def test_init_profile_research(repo, capsys):
    from conftest import Wk
    w = Wk(repo, capsys)
    assert w("init", "--prefix", "tp", "--profile", "research").code == 0
    assert w("new", "x", "-k", "hypothesis").code == 0
    assert w("new", "x", "-k", "bug").code != 0


def test_note_section(wk):
    h = hyp(wk)
    assert wk("note", h, "--section", "Claim", "a is b").code == 0
    assert wk("note", h, "--section", "Claim", "and c").code == 0
    assert "### Claim\na is b\nand c" in wk("show", h, "-l", 2).out
    assert wk("note", h, "--section", "Claim", "--replace", "only this").code == 0
    out = wk("show", h, "-l", 2).out
    assert "### Claim\nonly this\n" in out
    r = wk("note", h, "--section", "Result", "x")
    assert r.code == 5 and "Claim" in r.err
    r = wk("note", h, "--section", "Claim")
    assert r.code != 0


def test_verdict_evidence_review_due(wk):
    h = hyp(wk)
    f = new(wk, "f1", "-k", "finding")
    child = new(wk, "c1", "--parent", h)
    blocked = new(wk, "b1", "-g", "zz")
    assert wk("block", blocked, "--by", h).code == 0
    assert wk("verdict", h, "supported", "--why", "w").code == 5  # confidence required
    assert wk("verdict", h, "supported", "--confidence", "101", "--why", "w").code == 5
    assert wk("verdict", child, "open", "--why", "w").code == 5  # not a hypothesis
    assert wk("evidence", h, "--for", child, "--why", "w").code == 5  # not a finding
    c, d = wk.j("evidence", h, "--for", f, "--why", "saw it")
    assert c == 0 and set(d["review_due"]) == {child, blocked}
    assert wk("evidence", h, "--for", f, "--why", "again").code == 5
    c, d = wk.j("verdict", h, "supported", "--confidence", "70", "--why", "enough")
    assert c == 0 and d["confidence"] == "70"
    _, now = wk.j("now")
    assert {i["id"] for i in now["rereview"]} == {child, blocked}
    assert "evidence " + f in wk("show", child, "-l", 1).out
    assert wk("reviewed", child, "--why", "ok", "--cause", f"evidence {f}").code == 0
    out = wk("show", child, "-l", 1).out
    assert f"evidence {f}" not in out and f"verdict {h}" in out
    assert wk("reviewed", child, "--why", "ok").code == 0
    assert wk("reviewed", child, "--why", "ok").code == 5
    _, now = wk.j("now")
    assert {i["id"] for i in now["rereview"]} == {blocked}
    show = wk("show", h, "-l", 2).out
    assert "verdict supported 70: enough" in show and f"+{f}: saw it" in show


def test_evidence_trim(wk):
    h = hyp(wk)
    for i in range(23):
        f = new(wk, f"f{i}", "-k", "finding")
        assert wk("evidence", h, "--against", f, "--why", f"n{i}").code == 0
    out = wk("show", h, "-l", 2).out
    assert ": n22" in out and ": n0\n" not in out and ": n2\n" not in out and ": n3\n" in out


def test_area_trigger(wk, monkeypatch):
    monkeypatch.setenv("WK_NOW", "2030-01-01T10:00:00Z")
    t = new(wk, "p", "-g", "alpha/x")
    assert wk("park", t, "--until", "area:", "--resume", "r").code == 5
    r = wk("park", t, "--until", "area:perf", "--resume", "r")
    assert r.code == 0, r
    _, now = wk.j("now")
    assert t not in {i["id"] for i in now["due"]}
    monkeypatch.setenv("WK_NOW", "2030-01-02T10:00:00Z")
    new(wk, "f", "-k", "finding", "-g", "perf/sub")
    _, now = wk.j("now")
    assert t in {i["id"] for i in now["due"]}


def test_area_of_group():
    assert cmdutil.area_of_group("groups/perf/startup") == "perf"
    assert cmdutil.area_of_group("registers/limit/perf") == "perf"
