"""A format-1 store is readable, refuses writes, and `wk fsck --repair` migrates it (FORMAT 15 intro)."""
import re

from conftest import new


def _make_format1(wk):
    p = wk.store / "config.toml"
    text = p.read_text()
    text = re.sub(r"^format\s*=.*\n", "", text, flags=re.M)
    for t in ("sections", "scoring", "portfolio"):
        text = re.sub(rf"^\[{t}\].*?(?=^\[|\Z)", "", text, flags=re.M | re.S)
    p.write_text(text)
    for f in wk.store.rglob("*.idx"):
        f.unlink()
    return text


def test_format1_refuses_write_and_repair_migrates(wk):
    i = new(wk, "Old card", "--summary", "s")
    before = _make_format1(wk)
    assert "format" not in before
    assert wk("show", i).code == 0  # reads work
    r = wk("note", i, "x")
    assert r.code == 5 and "fsck --repair" in r.err + r.out
    r = wk("check")
    assert "format-old" in r.out and r.code == 6
    r = wk("fsck")
    assert r.code == 6 and "format-old" in r.out
    r = wk("fsck", "--repair")
    assert r.code == 0, r
    after = (wk.store / "config.toml").read_text()
    assert re.search(r"^format = 2", after, re.M)
    for t in ("sections", "scoring", "portfolio"):
        assert f"[{t}]" in after
    for line in before.split("\n"):  # no existing line changed
        assert line in after.split("\n")
    assert wk("fsck").code == 0 and wk("check").code == 0
    assert wk("note", i, "after migration").code == 0
    assert list(wk.store.rglob("*.idx"))
