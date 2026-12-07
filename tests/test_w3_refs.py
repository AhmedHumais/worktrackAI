"""Remote artifacts, metric keys, external refs (docs/FORMAT.md 15.17)."""
import os

from conftest import new
from worktrack.commands.links import parse_refs, render_refs
from worktrack.commands.registry import parse_metrics

HEX = "ab" * 32


def measure(wk, *args):
    code, d = wk.j("measure", "m", "--targets", "project", "--cmd", "c", *args)
    assert code == 0, d
    return d["id"]


def codes(wk):
    return {p["code"]: p for p in wk.j("check")[1]["problems"]}


def test_remote_artifact_unverified_and_hashed(wk):
    r1 = measure(wk, "--artifact-remote", "gpu1:/data/out.bin")
    r2 = measure(wk, "--artifact-remote", f"gpu2:/data/o.bin#sha256={HEX}", "--artifact-remote", "gpu3:rel/x")
    t1 = wk.j("show", r1, "-l", "2")[1]["text"]
    assert "remote://gpu1:/data/out.bin unverified" in t1
    assert f"remote://gpu2:/data/o.bin claimed-sha256:{HEX}" in wk.j("show", r2, "-l", "2")[1]["text"]
    r = wk("evidence", "ls")
    assert "unverified artifact" in r.out
    c = codes(wk)
    assert c["artifact-unverified"]["level"] == "info" and c["artifact-unverified"]["id"] in (r1, r2)
    assert not any(p["code"].startswith("evidence-artifact") for p in c.values())


def test_info_problems_do_not_fail_check(wk):
    measure(wk, "--artifact-remote", "gpu1:/x")
    assert wk("check").code == 0
    assert wk("measure", "m", "--targets", "project", "--cmd", "c", "--artifact", "nope.txt").code != 0


def test_remote_artifact_refused_forms(wk):
    for bad in ("nohost", "h:p;q", "h:p#sha256=zz", "h:p#md5=ab"):
        r = wk("measure", "m", "--targets", "project", "--cmd", "c", "--artifact-remote", bad)
        assert r.code == 2 or r.code == 5, (bad, r.code)
        assert "artifact-remote" in r.err or "artifact-remote" in r.out


def test_metric_keys_charset(wk):
    rid = measure(wk, "--metric", "val/loss.v2-a_b=0.5", "--metric", "Acc/top1=91%", "--metric", "t=3ms")
    s = wk.j("show", rid, "-l", "2")[1]["text"]
    assert "val/loss.v2-a_b=0.5" in s
    parsed = parse_metrics("val/loss.v2-a_b=0.5 Acc/top1=91% t=3ms")
    assert parsed[0] == ("val/loss.v2-a_b", "0.5", 0.5, "")
    assert parsed[1][0] == "Acc/top1" and parsed[1][3] == "%"
    rid2 = measure(wk, "--metric", "val/loss.v2-a_b=0.25")
    out = wk("evidence", "compare", rid, rid2).out
    assert "val/loss.v2-a_b" in out
    for bad in ("a b=1", "k:x=1", "k#=1", "é=1", "k?=1"):
        r = wk("measure", "m", "--targets", "project", "--cmd", "c", "--metric", bad)
        assert r.code != 0
    r = wk("measure", "m", "--targets", "project", "--cmd", "c", "--metric", "bad:key=1")
    msg = r.err + r.out
    assert "bad:key" in msg and "A-Z a-z 0-9 _ . - /" in msg and "fix" in msg.lower()
    assert "A-Z a-z 0-9" in " ".join(wk("measure", "--help").out.split())


def test_external_refs(wk, repo, tmp_path):
    sib = tmp_path / "sibling"
    sib.mkdir()
    f = sib / "notes.txt"
    f.write_text("\n".join(f"l{i}" for i in range(1, 10)) + "\n")
    (repo / "in.txt").write_text("a\nb\nc\n")
    a = new(wk, "item")
    code, d = wk.j("link", a, "--ref", str(f) + "#L2-L3")
    assert code == 0 and d["link"]["ext"] is True
    rel = os.path.relpath(f, repo)
    assert rel.startswith("..")
    assert wk.j("link", a, "--ref", rel + "#L1")[1]["link"]["ext"] is True
    code, d = wk.j("link", a, "--ref", str(repo / "in.txt"))  # absolute inside the root: stored relative
    assert code == 0 and d["link"]["path"] == "in.txt" and "ext" not in d["link"]
    line = wk.j("show", a, "-l", "2")[1]["text"]
    assert f"({f}#L2-L3) h=" in line and " ext" in line
    assert parse_refs(render_refs(parse_refs(f"[x](/a/b.md#L1) h=1a2b3c4d ext; [y](z.md)")))[0]["ext"]
    assert "ref-unreachable" not in codes(wk)
    # the file moves lines: relocation still runs when reachable
    f.write_text("new\n" + f.read_text())
    assert "ref-moved" in codes(wk)
    # unreachable: info only, exit code 0
    f.rename(sib / "gone.txt")
    c = codes(wk)
    assert c["ref-unreachable"]["level"] == "info"
    (sib / "gone.txt").rename(f)
    f.write_text("x\n")


def test_unreachable_ref_exit_code(wk, repo, tmp_path):
    sib = tmp_path / "sib2"
    sib.mkdir()
    (sib / "n.txt").write_text("1\n2\n")
    a = new(wk, "item")
    assert wk("link", a, "--ref", str(sib / "n.txt")).code == 0
    (sib / "n.txt").unlink()
    r = wk("check")
    assert "ref-unreachable" in r.out and r.code == 0
    (repo / "x.txt").write_text("1\n")
    assert wk("link", a, "--ref", "x.txt").code == 0
    (repo / "x.txt").unlink()
    assert wk("check").code == 6
