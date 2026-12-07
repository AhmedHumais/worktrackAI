"""INDEX.md (FORMAT 15.14): the entry point of a store. Regenerated with WORKLIST.md; links point at the
exact lines of each card; bounded by budgets.index_lines; deterministic; never a group."""
import re

from conftest import new

from worktrack.store import Store

LINK = re.compile(r"\[([^\]]+)\]\(([^)#]+)#L(\d+)-L(\d+)\)")


def index(wk):
    return (wk.store / "INDEX.md").read_text(encoding="utf-8")


def regen(wk):
    Store.discover(str(wk.root)).regen_works()


def test_index_exists_after_init_and_new(wk):
    assert (wk.store / "INDEX.md").exists()
    i = new(wk, "First item")
    text = index(wk)
    assert text.startswith("# testproj\n> Map of this work store. Start with: wk context <id> (or wk now). "
                           "Links point at exact card lines.\n")
    for h in ("## Areas", "## Registers", "## Evidence", "## Pool"):
        assert h in text
    assert f"[{i}](groups/inbox.md#L" in text  # the default group's top item


def test_counts_and_top_links_by_rank(wk):
    a = new(wk, "Work A", "--group", "core/cli")
    b = new(wk, "Work B", "--group", "core/cli")
    c = new(wk, "Work C", "--group", "core/cli")
    assert wk("claim", a).code == 0  # a is active: 3 live, 1 active, 2 open
    lines = index(wk).splitlines()
    area = [ln for ln in lines if ln.startswith("- [core/cli](groups/core/cli.md): ")]
    assert len(area) == 1
    assert area[0].startswith("- [core/cli](groups/core/cli.md): 3 live, 1 active, 2 open; top: ")
    top = LINK.findall(area[0])
    assert [t[0] for t in top] == [b, c]  # a is active, not open; the open ones by rank


def test_registers_and_evidence_and_pool_counts(wk):
    q = new(wk, "Is it fast?", "--kind", "question", "--register")
    t = new(wk, "some work")
    wk.j("measure", "m", "--targets", t, "--cmd", "c")
    o = new(wk, "Opt", "--option", "--summary", "pool text")
    text = index(wk)
    assert "- [question/general](registers/question/general.md): 1 live" in text
    assert re.search(r"^- \[general/\d{4}-\d{2}\]\(evidence/general/\d{4}-\d{2}\.md\): 1 records$", text, re.M)
    assert "## Pool\n- 1 options; top: [" + o in text and f"{o}](groups/inbox.md#L" in text
    assert q in (wk.store / "registers/question/general.md").read_text(encoding="utf-8")


def test_every_link_resolves_to_the_card_lines(wk):
    new(wk, "Work A", "--group", "core/cli")
    new(wk, "Work B", "--group", "core/cli")
    new(wk, "Opt", "--option", "--summary", "pool text")
    regen(wk)
    links = LINK.findall(index(wk)) + LINK.findall((wk.store / "WORKLIST.md").read_text(encoding="utf-8"))
    assert links
    for cid, path, a, b in links:
        lines = (wk.store / path).read_text(encoding="utf-8").splitlines()
        a, b = int(a), int(b)
        assert lines[a - 1].startswith(f"## {cid} · "), (cid, lines[a - 1])
        assert not any(ln.startswith("## ") for ln in lines[a:b]), cid  # the span is that card only


def test_bounded_by_index_lines_budget(wk):
    cfg = wk.store / "config.toml"
    cfg.write_text(cfg.read_text(encoding="utf-8").replace("[budgets]\n", "[budgets]\nindex_lines = 8\n", 1),
                   encoding="utf-8")
    for n in range(6):
        new(wk, f"Work {n}", "--group", f"core/g{n}")
    lines = index(wk).splitlines()
    assert len(lines) == 8
    assert lines[-1] == "… more: wk ls"


def test_deterministic_across_regenerations(wk):
    for n in range(3):
        new(wk, f"Work {n}", "--group", f"core/g{n % 2}")
    new(wk, "Opt", "--option", "--summary", "pool text")
    regen(wk)
    first = index(wk)
    regen(wk)
    assert index(wk) == first
    regen(wk)
    assert index(wk) == first


def test_index_is_not_a_group(wk):
    new(wk, "Work A", "--group", "core/cli")
    regen(wk)
    assert not any("INDEX" in k for k in Store.discover(str(wk.root)).group_keys())


def _idx_file(wk, group):
    return Store.discover(str(wk.root)).idx_path(group)


def test_idx_rows_carry_series_etype_targets(wk):
    t = new(wk, "latency work")
    code, d = wk.j("measure", "p99", "--targets", t, "--series", "p99-trend", "--area", "perf", "--cmd", "bench")
    assert code == 0
    st = Store.discover(str(wk.root))
    rows = st.all_rows()
    row = rows[d["id"]]
    assert row["series"] == "p99-trend"
    assert row["targets"] == t
    head, _ = st.read_idx(d["group"])
    assert head is not None
    assert "series\tetype\ttargets" in _idx_file(wk, d["group"]).read_text(encoding="utf-8").split("\n")[1]


def test_old_column_idx_is_rebuilt(wk):
    t = new(wk, "latency work")
    code, d = wk.j("measure", "p99", "--targets", t, "--series", "p99-trend", "--area", "perf", "--cmd", "bench")
    assert code == 0
    p = _idx_file(wk, d["group"])
    lines = p.read_text(encoding="utf-8").split("\n")
    old = ["id", "start", "end", "rev", "state", "kind", "rank", "hash", "sechash", "parent", "claim", "lease",
           "resurface", "closed", "updated", "since", "branch", "lane", "worktree", "blocked-by", "waits-on",
           "active", "reason", "prev-worktree", "created", "parked", "mode", "value", "odds", "cost", "info",
           "verdict", "confidence", "evidence", "review-due", "source", "archived", "next", "title"]
    lines[1] = "\t".join(old)
    lines = [ln.rsplit("\t", 3)[0] if i >= 2 and ln else ln for i, ln in enumerate(lines)]
    p.write_text("\n".join(lines), encoding="utf-8")
    st = Store.discover(str(wk.root))
    assert st.read_idx(d["group"]) == (None, {})  # stale: not trusted
    assert st.all_rows()[d["id"]]["series"] == "p99-trend"  # rebuilt from the group file
    assert wk("fsck", "--repair").code == 0
    assert "series\tetype\ttargets" in p.read_text(encoding="utf-8").split("\n")[1]
    assert st.read_idx(d["group"])[0] is not None


def test_hand_edited_index_is_reported_and_repaired(wk):
    new(wk, "Work A")
    idx = wk.store / "INDEX.md"
    idx.write_text("# hand edited\n", encoding="utf-8")
    r = wk("fsck", "--json")
    assert r.code != 0
    assert any(p["code"] == "index-stale" for p in r.json["problems"])
    assert "wk fsck --repair" in r.out
    assert wk("fsck", "--repair").code == 0
    assert index(wk).startswith("# testproj\n")
    assert wk("fsck").code == 0
