"""init / new / show / ls / find / note: the formats and the exact-read contract."""
import re

from conftest import new


def test_init_layout(wk):
    s = wk.store
    for p in ["config.toml", "WORKLIST.md", "groups", "registers", "journal", ".gitignore"]:
        assert (s / p).exists(), p
    assert (s / ".git").exists()  # own repo by default
    r = wk("init", "--prefix", "tp")
    assert r.code == 5 and "fix:" in r.err  # refuses to re-init, prints a fix


def test_new_id_format_and_card(wk):
    i = new(wk, "First task", "--summary", "Why and what.", "--when", "unit test passes")
    assert re.fullmatch(r"tp-[0-9a-z]{6,}", i)
    text = (wk.store / "groups" / "inbox.md").read_text()
    assert f"## {i} · First task" in text
    assert f"<!-- /{i} -->" in text
    for sec in ["### Summary", "### Close when", "### Resume", "### Log", "### Links"]:
        assert sec in text
    assert "- [ ] unit test passes" in text
    idx = (wk.store / "groups" / "inbox.idx").read_text()
    assert i in idx


def test_show_levels_exact_range(wk):
    i = new(wk, "Range check", "--summary", "line one\nline two")
    code, d = wk.j("show", i, "-l", "2")
    assert code == 0
    lines = (wk.store / d["file"]).read_text().splitlines()
    s, e = d["range"]
    assert lines[s - 1].startswith(f"## {i} ·")
    assert lines[e - 1] == f"<!-- /{i} -->"
    assert d["text"].rstrip("\n") == "\n".join(lines[s - 1:e])
    _, d1 = wk.j("show", i, "-l", "1")
    assert len(d1["text"]) < len(d["text"]) and "line one" in d1["text"]
    _, d0 = wk.j("show", i, "-l", "0")
    assert d0["text"].count("\n") <= 1 and i in d0["text"]
    r = wk("show", i)  # plain text carries file:range
    assert f"{d['file']}:{s}-{e}" in r.out


def test_works_md_ids_only_no_paths(wk):
    i = new(wk, "Listed item")
    w = (wk.store / "WORKLIST.md").read_text()
    line = [ln for ln in w.splitlines() if i in ln][0]
    assert f"[{i}](groups/inbox.md#L" in line  # the id is a link to its card lines (FORMAT 15.14)
    plain = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", line)
    assert "/" not in plain.split(i, 1)[1] and ".md" not in plain
    assert line.startswith("1. ")  # first in the QUEUE section


def test_unknown_id_not_found_with_fix(wk):
    r = wk("show", "tp-zzzzzz")
    assert r.code == 3 and "fix:" in r.err
    code, d = wk.j("show", "tp-zzzzzz")
    assert code == 3 and d["ok"] is False and d["fix"]


def test_ls_filters_and_registers(wk):
    a = new(wk, "Work A", "--group", "core/cli")
    q = new(wk, "Is X needed?", "--kind", "question", "--register", "--area", "core")
    assert (wk.store / "registers" / "question" / "core.md").exists()
    _, d = wk.j("ls", "--group", "core/cli")
    assert [x["id"] for x in d["items"]] == [a]
    _, d = wk.j("ls", "--kind", "question")
    assert [x["id"] for x in d["items"]] == [q]


def test_note_appends_log_and_bumps_rev(wk):
    i = new(wk, "Noted")
    _, before = wk.j("show", i, "-l", "2")
    assert wk("note", i, "found the cause").code == 0
    _, after = wk.j("show", i, "-l", "2")
    assert "found the cause" in after["text"]
    assert after["rev"] == before["rev"] + 1


def test_if_rev_conflict(wk):
    i = new(wk, "Guarded")
    _, d = wk.j("show", i)
    wk("note", i, "someone else wrote")
    r = wk("resume", i, "--set", "my resume", "--if-rev", d["rev"])
    assert r.code == 4 and "fix:" in r.err


def test_find_hits_live_and_text(wk):
    a = new(wk, "Parser crash on empty input", "--summary", "segfault in tokenizer")
    new(wk, "Unrelated")
    _, d = wk.j("find", "tokenizer")
    assert [h["id"] for h in d["hits"]] == [a]
    assert d["hits"][0]["range"][0] >= 1
    _, d = wk.j("find", a)
    assert d["hits"][0]["id"] == a


def test_mv_and_split_keep_ids(wk):
    p = new(wk, "Epic", "--kind", "epic", "--group", "core/big")
    c1 = new(wk, "Child 1", "--group", "core/big", "--parent", p)
    c2 = new(wk, "Child 2", "--group", "core/big", "--parent", p)
    other = new(wk, "Other", "--group", "core/big")
    assert wk("mv", other, "core/misc").code == 0
    _, d = wk.j("show", other)
    assert d["group"] == "core/misc"
    assert wk("split", "core/big", "core/child", "--parent", p).code == 0
    for c in (c1, c2):
        assert wk.j("show", c)[1]["group"] == "core/child"
    assert wk.j("show", p)[1]["group"] == "core/big"
    assert "Child 1" not in (wk.store / "groups/core/big.md").read_text()
    assert wk("fsck").code == 0


def test_journal_per_writer_per_month(wk, monkeypatch):
    new(wk, "One")
    monkeypatch.setenv("WK_WRITER", "hostB-other")
    new(wk, "Two")
    files = sorted(p.name for p in (wk.store / "journal").rglob("*.jsonl"))
    assert files == ["hosta-proj.jsonl", "hostb-other.jsonl"]  # writer names are slugs


def test_autocommit(wk):
    from conftest import git
    n0 = int(git(wk.store, "rev-list", "--count", "HEAD"))
    new(wk, "Committed")
    assert int(git(wk.store, "rev-list", "--count", "HEAD")) == n0 + 1
    assert git(wk.store, "status", "--porcelain") == ""
