"""Evidence registry (docs/FORMAT.md 15.13): wk measure, wk evidence ls|show|compare, proofs, checks."""
from conftest import new


def measure(wk, what, *args):
    code, d = wk.j("measure", what, *args)
    assert code == 0, d
    return d["id"]


def test_measure_captures_conditions(wk):
    t = new(wk, "latency work")
    rid = measure(wk, "p99 latency", "--targets", t, "--metric", "p99=0.61ms", "--cond", "load=idle",
                  "--cmd", "bench --fast", "--area", "perf", "--verdict", "pass", "--result", "p99 0.61 ms")
    assert rid.startswith("ev-")
    code, d = wk.j("show", rid, "-l", "2")
    assert code == 0
    assert d["state"] == "record" and d["group"].startswith("evidence/perf/")
    assert "load=idle" in d["text"] and "commit=" in d["text"] and "wk=" in d["text"]
    conds = wk.j("measure", "again", "--targets", "project", "--cmd", "x")[1]["conditions"]
    assert conds["dirty"] in ("yes", "no") and conds["python"] and conds["by"] == "agent1@hosta-proj"
    assert (wk.store / "evidence" / "perf").is_dir()


def test_target_must_exist(wk):
    r = wk("measure", "x", "--targets", "tp-nope00", "--cmd", "c")
    assert r.code == 3
    r = wk("measure", "x", "--targets", "group:nowhere", "--cmd", "c")
    assert r.code == 3
    assert wk("measure", "x", "--targets", "project", "--cmd", "c").code == 0


def test_records_absent_from_work_views_and_refused(wk):
    t = new(wk, "some work")
    rid = measure(wk, "m", "--targets", t, "--cmd", "c")
    assert rid not in (wk.store / "WORKLIST.md").read_text()
    assert rid not in wk("now").out
    assert rid not in wk("ls").out and rid not in wk("pool", "--all").out
    assert rid in wk("ls", "--all").out
    for cmd in (("claim", rid), ("park", rid, "--resume", "r", "--until", "date:2030-01-01"),
                ("close", rid, "--reason", "dropped", "--why", "x"), ("commit", rid),
                ("order", rid, "top", "--why", "x")):
        assert wk(*cmd).code == 5, cmd


def test_append_only(wk):
    rid = measure(wk, "m", "--targets", "project", "--cmd", "c")
    code, d = wk.j("note", rid, "--section", "Notes", "a later remark")
    assert code == 0
    assert "a later remark" in wk("show", rid, "-l", "2").out
    assert wk("note", rid, "--section", "Summary", "hi").code == 0  # free sections may grow
    assert wk("mv", rid, "inbox").code == 5
    from worktrack.store import Store
    st = Store.discover()
    import pytest
    from worktrack.util import WkError
    with st.write([st.group_of(rid)], "x") as tx:
        c = tx.card(rid)
        c.fields["verdict"] = "pass"
        with pytest.raises(WkError) as e:
            tx.put(c, op="x")
        assert e.value.code == 5
        c = tx.card(rid)
        c.title = "other"
        with pytest.raises(WkError):
            tx.put(c, op="x")


def test_supersedes_listed_in_reverse(wk):
    a = measure(wk, "m", "--targets", "project", "--cmd", "c")
    b = measure(wk, "m fixed", "--targets", "project", "--cmd", "c", "--supersedes", a)
    assert f"superseded by {b}" in wk("evidence", "ls").out
    assert f"superseded by: {b}" in wk("show", a).out
    assert wk("measure", "x", "--targets", "project", "--supersedes", "ev-zzzzzz").code == 5


def test_ls_filters(wk):
    t = new(wk, "w")
    a = measure(wk, "alpha", "--targets", t, "--series", "s1", "--cmd", "c", "--metric", "x=1ms")
    b = measure(wk, "beta", "--targets", "project", "--series", "s2", "--cmd", "c")
    c = measure(wk, "gamma", "--targets", "group:inbox", "--cmd", "c")
    ls = lambda *a_: [i["id"] for i in wk.j("evidence", "ls", *a_)[1]["items"]]
    assert set(ls()) == {a, b, c}
    assert ls("--target", t) == [a]
    assert ls("--project") == [b]
    assert ls("--series", "s2") == [b]
    assert ls("--target", "group:inbox") == [c]
    assert ls("--since", "1d") != []
    assert ls("--since", "2999-01-01") == []
    assert "alpha · measurement · info · x=1ms" in wk("evidence", "ls", "--target", t).out
    out = wk("show", t).out
    assert a in out and "records:" in out
    assert c in wk("show", "group:inbox").out


def test_compare(wk):
    a = measure(wk, "m", "--targets", "project", "--cmd", "c", "--metric", "p50=50us", "--metric", "loss=0/10",
                "--cond", "load=idle")
    b = measure(wk, "m", "--targets", "project", "--cmd", "c", "--metric", "p50=60us", "--metric", "loss=0/12",
                "--cond", "load=idle")
    c = measure(wk, "m", "--targets", "project", "--cmd", "c", "--metric", "p50=60us", "--cond", "load=high")
    out = wk("evidence", "compare", a, b).out
    assert "p50: 50us -> 60us (+10us, +20.0%)" in out
    assert "loss: 0/10 -> 0/12 (not comparable)" in out
    assert "comparable: yes" in out
    out = wk("evidence", "compare", a, c).out
    assert "load: idle | high" in out and "comparable: no" in out
    assert wk("evidence", "compare", a).code == 2


def test_hypothesis_accepts_record(wk):
    h = new(wk, "claim", "--kind", "hypothesis")
    rid = measure(wk, "m", "--targets", h, "--cmd", "c")
    assert wk("evidence", h, "--for", rid, "--why", "supports").code == 0
    assert wk("evidence", h, "--against", rid, "--why", "x").code == 0
    assert wk("evidence", h, "--for", h, "--why", "x").code == 5


def test_proof(wk):
    w = new(wk, "work")
    ok = measure(wk, "good", "--targets", w, "--cmd", "c", "--verdict", "pass")
    bad = measure(wk, "bad", "--targets", w, "--cmd", "c", "--verdict", "fail")
    assert wk("close", w, "--reason", "done", "--proof", f"evidence:{bad}").code == 5
    assert wk("close", w, "--reason", "done", "--proof", "evidence:ev-nope").code == 5
    assert wk("close", w, "--reason", "done", "--proof", f"bench:{bad}").code == 5
    code, d = wk.j("close", w, "--reason", "done", "--proof", f"evidence:{ok}")
    assert code == 0 and d["proof"] == f"evidence:{ok}"
    w2 = new(wk, "work2")
    assert wk("close", w2, "--reason", "done", "--proof", f"bench:{ok}").code == 0
    w3 = new(wk, "work3")
    assert wk("close", w3, "--reason", "done", "--proof", "bench:legacy-name").code == 0


def test_check_problems(wk, repo):
    script = repo / "run.sh"
    script.write_text("echo 1\n")
    art = repo / "out.txt"
    art.write_text("one\n")
    rid = measure(wk, "m", "--targets", "project", "--cmd", "c", "--script", "run.sh", "--artifact", "out.txt",
                  "--artifact", "https://example.org/x")
    good = wk.j("check")[1]["problems"]
    assert [p for p in good if p["code"].startswith("evidence")] == []
    art.write_text("two\n")
    script.write_text("echo 2\n")
    codes = {p["code"] for p in wk.j("check")[1]["problems"]}
    assert {"evidence-artifact-changed", "evidence-script-changed"} <= codes
    art.unlink()
    assert "evidence-artifact-missing" in {p["code"] for p in wk.j("check")[1]["problems"]}
    # a record made with no method and no conditions
    from worktrack.commands.registry import create_record
    from worktrack.store import Store
    st = Store.discover()
    c, _, _ = create_record(st, "bare", {"targets": ["project"]}, auto=False)
    codes = {(p["code"], p["id"]) for p in wk.j("check")[1]["problems"]}
    assert ("evidence-no-conditions", c.id) in codes and ("evidence-no-method", c.id) in codes
    assert ("evidence-no-method", rid) not in codes
