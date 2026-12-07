"""refs and related links, anchor durability (docs/FORMAT.md 15.14)."""
import json

from conftest import new
from worktrack.commands.links import parse_refs, render_refs, slug

SRC = "\n".join(f"line {i}" for i in range(1, 21)) + "\n"


def mk(repo, name="src.txt", text=SRC):
    (repo / name).write_text(text)


def codes(wk, cid=None):
    _, d = wk.j("check")
    return sorted(p["code"] for p in d["problems"] if cid is None or p["id"] == cid)


def test_slug_and_roundtrip():
    assert slug("Lane Lock: the (design)!") == "lane-lock-the-design"
    r = parse_refs("[a b](x/y.md#L1-L3) h=1a2b3c4d; [z](q.md)")
    assert r[0] == {"label": "a b", "path": "x/y.md", "anchor": "L1-L3", "h": "1a2b3c4d"}
    assert r[1]["anchor"] == "" and r[1]["h"] is None
    assert render_refs(r) == "[a b](x/y.md#L1-L3) h=1a2b3c4d; [z](q.md)"


def test_add_ref_and_related(wk, repo):
    mk(repo)
    a, b = new(wk, "first"), new(wk, "second")
    code, d = wk.j("link", a, "--ref", "src.txt#L3-L5", "--label", "span", "--why", "the code")
    assert code == 0, d
    assert d["link"]["h"] and d["link"]["anchor"] == "L3-L5"
    assert wk("link", a, "--ref", "src.txt").code == 0
    assert wk("link", a, "--ref", "src.txt#L3-L5").code != 0  # duplicate refused
    assert wk("link", a, "--related", b, "--role", "implements").code == 0
    assert wk("link", a, "--related", "group:nope").code != 0
    assert wk("link", a, "--related", "tp-zzzzzz").code != 0
    text = "\n".join(f.read_text() for f in wk.store.rglob("*.md"))
    assert "[span](src.txt#L3-L5) h=" in text and f"related: {b} (implements)" in text
    assert wk("check").code in (0, 1) and "ref-" not in wk("check").out
    j = [json.loads(x) for x in (wk.store / "journal").rglob("*.jsonl") for x in x.read_text().splitlines()] \
        if (wk.store / "journal").exists() else []
    assert not j or any(e.get("op") == "link" for e in j)


def test_bad_path_refused(wk, repo):
    mk(repo)
    a = new(wk, "x")
    assert wk("link", a, "--ref", "nope.txt#L1").code != 0
    assert wk("link", a, "--ref", "../outside.txt").code != 0
    assert wk("link", a, "--ref", "src.txt#L99").code != 0
    assert wk("link", a, "--ref", "src.txt#no-such-heading").code != 0
    assert wk("link", a).code != 0


def test_relocation_after_insert(wk, repo):
    mk(repo)
    a = new(wk, "x")
    assert wk("link", a, "--ref", "src.txt#L5-L7").code == 0
    assert codes(wk) == []
    (repo / "src.txt").write_text("new 1\nnew 2\nnew 3\n" + SRC)
    assert "ref-moved" in codes(wk, a)
    assert wk("check").code != 0
    r = wk("fsck", "--repair")
    assert "anchor relocated" in r.out and "L5-L7 -> #L8-L10" in r.out
    assert "ref-moved" not in codes(wk, a)
    assert "src.txt#L8-L10" in "\n".join(f.read_text() for f in wk.store.rglob("*.md"))
    ev = [json.loads(l) for f in wk.store.rglob("*.jsonl") for l in f.read_text().splitlines()]
    assert any(e.get("op") == "ref-relocate" and "anchor relocated" in e.get("why", "") for e in ev)
    assert wk("fsck").code == 0


def test_deleted_text_broken_and_deleted_file_missing(wk, repo):
    mk(repo)
    mk(repo, "other.txt")
    a = new(wk, "x")
    assert wk("link", a, "--ref", "src.txt#L5-L7").code == 0
    assert wk("link", a, "--ref", "other.txt").code == 0
    (repo / "src.txt").write_text("totally different\ncontent\n")
    (repo / "other.txt").unlink()
    got = codes(wk, a)
    assert "ref-broken" in got and "ref-missing-file" in got
    _, d = wk.j("check")
    fixes = [p["fix"] for p in d["problems"] if p["code"] == "ref-broken"]
    assert "wk unlink" in fixes[0]
    wk("fsck", "--repair")
    assert "ref-broken" in codes(wk, a)  # repair never drops a ref


def test_heading_anchor(wk, repo):
    md = "# Title\n\nintro\n\n## Lane lock\n\nbody one\n\n### Sub\n\nsub\n\n## Other\n\nx\n"
    mk(repo, "doc.md", md)
    a = new(wk, "x")
    code, d = wk.j("link", a, "--ref", "doc.md#lane-lock")
    assert code == 0, d
    assert codes(wk, a) == []
    # moves down: heading anchors keep resolving; deleting the heading breaks them
    (repo / "doc.md").write_text("pre\n\n" + md)
    assert codes(wk, a) == []
    (repo / "doc.md").write_text("# Title\n\nnothing\n")
    assert "ref-broken" in codes(wk, a)


def test_unlink_needs_why(wk, repo):
    mk(repo)
    a, b = new(wk, "x"), new(wk, "y")
    wk("link", a, "--ref", "src.txt#L1-L2")
    wk("link", a, "--related", b)
    assert wk("unlink", a, "--ref", "src.txt#L1-L2").code != 0
    assert wk("unlink", a, "--related", b).code != 0
    assert wk("unlink", a, "--ref", "src.txt#L1-L2", "--why", "obsolete").code == 0
    assert wk("unlink", a, "--related", b, "--why", "wrong item").code == 0
    assert "refs:" not in "\n".join(f.read_text() for f in wk.store.rglob("*.md"))
    assert wk("unlink", a, "--ref", "src.txt#L1-L2", "--why", "again").code != 0
