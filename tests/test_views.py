"""wk tree and wk research (docs/FORMAT.md 15.9)."""
from pathlib import Path

from conftest import new


def hyp(wk, title, *args):
    return new(wk, title, "-k", "hypothesis", *args)


def test_tree_indents_children_in_rank_order(wk):
    root = new(wk, "root item")
    a = new(wk, "child a", "--parent", root)
    b = new(wk, "child b", "--parent", root)
    g = new(wk, "grandchild", "--parent", a)
    r = wk("tree", root)
    assert r.code == 0, r
    lines = r.out.rstrip("\n").split("\n")
    assert lines[0] == f"{root} [open] root item · work"
    assert lines[1] == f"  {a} [open] child a · work"
    assert lines[2] == f"    {g} [open] grandchild · work"
    assert lines[3] == f"  {b} [open] child b · work"


def test_tree_hypothesis_shows_verdict_and_confidence(wk):
    root = hyp(wk, "h root")
    wk("verdict", root, "supported", "--confidence", "70", "--why", "x")
    r = wk("tree", root)
    assert r.out.rstrip("\n") == f"{root} [open] h root · hypothesis · supported 70"


def test_tree_depth_limits_levels(wk):
    root = new(wk, "root")
    a = new(wk, "child", "--parent", root)
    new(wk, "grandchild", "--parent", a)
    r = wk("tree", root, "--depth", "1")
    lines = r.out.rstrip("\n").split("\n")
    assert len(lines) == 2
    assert lines[1].startswith("  " + a)


def test_tree_json_is_nested(wk):
    root = new(wk, "root")
    a = new(wk, "child", "--parent", root)
    g = new(wk, "grandchild", "--parent", a)
    code, data = wk.j("tree", root)
    assert code == 0
    assert data["id"] == root and data["state"] == "open" and data["kind"] == "work"
    assert [c["id"] for c in data["children"]] == [a]
    assert [c["id"] for c in data["children"][0]["children"]] == [g]
    assert "more" not in data


def test_tree_skips_records_and_keeps_closed(wk):
    root = new(wk, "root")
    done = new(wk, "finished child", "--parent", root)
    wk("close", done, "--reason", "dropped", "--why", "not needed")
    code, data = wk.j("tree", root)
    assert code == 0
    assert [c["id"] for c in data["children"]] == [done]
    assert data["children"][0]["state"] == "dropped"


def test_tree_line_budget_adds_more(wk):
    root = new(wk, "root")
    for i in range(4):
        new(wk, f"child {i}", "--parent", root)
    cfg = Path(wk.store) / "config.toml"
    cfg.write_text(cfg.read_text().replace("tree_lines = 60", "tree_lines = 3"))
    r = wk("tree", root)
    lines = r.out.rstrip("\n").split("\n")
    assert len(lines) == 4
    assert lines[-1] == "… 2 more"


def test_tree_unknown_id_is_not_found(wk):
    r = wk("tree", "tp-nope")
    assert r.code != 0
    assert "no item" in r.err


def test_research_lists_verdict_trend_and_evidence(wk):
    h = hyp(wk, "h one")
    f1 = new(wk, "finding one", "-k", "finding")
    f2 = new(wk, "finding two", "-k", "finding")
    wk("verdict", h, "supported", "--confidence", "60", "--why", "first")
    wk("verdict", h, "refuted", "--confidence", "30", "--why", "second")
    wk("evidence", h, "--for", f1, "--why", "x")
    wk("evidence", h, "--against", f2, "--why", "y")
    r = wk("research")
    assert r.code == 0, r
    assert r.out.rstrip("\n") == f"{h} · h one · refuted 30 · trend 60→30 · evidence +1/-1"


def test_research_open_and_closed_hypotheses(wk):
    h_open = hyp(wk, "open one")
    h_closed = hyp(wk, "closed one")
    wk("close", h_closed, "--reason", "dropped", "--why", "moot")
    code, data = wk.j("research")
    assert code == 0
    by_id = {i["id"]: i for i in data["items"]}
    assert set(by_id) == {h_open, h_closed}
    assert by_id[h_open]["verdict"] == "open"
    assert by_id[h_open]["trend"] == []
    assert by_id[h_closed]["state"] == "dropped"
    assert (by_id[h_open]["for"], by_id[h_open]["against"]) == (0, 0)


def test_research_trend_keeps_last_five(wk):
    h = hyp(wk, "many verdicts")
    for c in (10, 20, 30, 40, 50, 60):
        wk("verdict", h, "inconclusive", "--confidence", str(c), "--why", "again")
    code, data = wk.j("research")
    assert data["items"][0]["trend"] == ["20", "30", "40", "50", "60"]


def test_research_area_filter(wk):
    ha = hyp(wk, "in alpha", "--area", "alpha")
    hb = hyp(wk, "in beta", "--area", "beta")
    code, data = wk.j("research", "--area", "alpha")
    assert code == 0
    assert [i["id"] for i in data["items"]] == [ha]
    assert data["items"][0]["area"] == "alpha"
    assert hb not in [i["id"] for i in data["items"]]


def test_research_empty(wk):
    r = wk("research")
    assert r.code == 0
    assert r.out.strip() == "(no hypotheses)"


def test_trend_reads_bounded_window_and_small_output_is_unchanged(wk):
    from worktrack import journal
    from worktrack.commands import views

    h = hyp(wk, "bounded trend")
    for c in (10, 20, 30):
        wk("verdict", h, "inconclusive", "--confidence", str(c), "--why", "old")
    before = wk.j("research")[1]["items"][0]["trend"]
    assert before == ["10", "20", "30"]  # small journal: same as a full read
    # push the old verdicts beyond the scan window with noise in the same writer file
    path = list(journal.files(wk.store))[-1]
    noise = [{"op": "noise", "id": "", "ts": "2000-01-01T00:00:00+00:00"}] * (views.TREND_SCAN + 1)
    journal.append(path, noise)
    wk("verdict", h, "inconclusive", "--confidence", "40", "--why", "new")
    code, data = wk.j("research")
    assert code == 0
    assert data["items"][0]["trend"] == ["40"]


def test_tail_file_matches_read_file_across_blocks(tmp_path):
    from worktrack import journal

    p = tmp_path / "w.jsonl"
    evs = [{"n": i, "pad": "x" * (i % 17)} for i in range(50)]
    journal.append(str(p), evs)
    with open(p, "a", encoding="utf-8") as f:
        f.write('{"torn": ')  # a torn last line is ignored
    full = journal.read_file(p)
    for block in (1, 7, 64, 65536):
        for limit in (0, 1, 5, 49, 50, 500):
            assert journal.tail_file(p, limit, block=block) == full[len(full) - min(limit, len(full)):]
    assert journal.tail_file(tmp_path / "missing.jsonl", 5) == []
