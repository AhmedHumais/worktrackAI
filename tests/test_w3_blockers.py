from conftest import new


def _blocked(wk):
    a, b, c = new(wk, "A"), new(wk, "B"), new(wk, "C")
    w = new(wk, "W", "--blocked-by", a, b, c)
    return a, b, c, w


def test_ls_shows_all_blockers_and_live_count(wk):
    a, b, c, w = _blocked(wk)
    out = wk("ls").out
    line = [x for x in out.splitlines() if w in x][0]
    assert f"blocked-by {a},{b},{c} (3 live)" in line and "until after:" not in line
    assert f"blocked-by {a},{b},{c} (3 live)" in (wk.store / "WORKLIST.md").read_text()


def test_resurface_only_when_all_closed(wk):
    a, b, c, w = _blocked(wk)
    for x in (a, b):
        assert wk("close", x, "--reason", "dropped", "--why", "test").code == 0
    assert "(1 live)" in [x for x in wk("ls").out.splitlines() if w in x][0]
    assert w not in wk("now").out.split("## Due")[-1] if "## Due" in wk("now").out else True
    assert wk("close", c, "--reason", "dropped", "--why", "test").code == 0
    line = [x for x in wk("ls").out.splitlines() if w in x][0]
    assert "[blocked]" not in line and "(0 live)" not in line  # 0.4.1: the last close unblocks it


def test_trigger_due_unit():
    from worktrack.cmdutil import trigger_due
    from worktrack.util import now
    rows = {"a": {"state": "done"}, "b": {"state": "open"}}
    row = {"blocked-by": "a,b"}
    assert not trigger_due(rows, "after:a", now(), row)
    rows["b"]["state"] = "dropped"
    assert trigger_due(rows, "after:a", now(), row)
    assert trigger_due(rows, "after:a", now(), None)
    assert not trigger_due(rows, "after:zz", now(), {"blocked-by": "zz,a"})
