"""Crash safety: a writer killed mid-write never corrupts a group; `wk fsck --repair` restores it."""
import os
import signal
import time

import pytest

from conftest import new


@pytest.mark.parametrize("point", ["after-journal", "after-group", "after-idx"])
def test_kill_at_fault_points_then_fsck(wk, point):
    i = new(wk, "Victim", "--summary", "keep me")
    r = wk.run("note", i, "the crashing write", env={"WK_CRASH_AT": point})
    assert r.code == 137 or r.code < 0 or r.code == 9, r
    r = wk("fsck")
    if point != "after-idx":
        assert r.code == 6, r  # the damage is seen
    assert wk("fsck", "--repair").code == 0
    assert wk("fsck").code == 0
    _, d = wk.j("show", i, "-l", "2")
    assert "keep me" in d["text"] and "the crashing write" in d["text"]  # the journal intent is applied
    assert not list(wk.store.rglob("*.tmp"))


def test_sigkill_during_write_loop(wk):
    ids_ = [new(wk, f"loop {n}") for n in range(3)]
    script = ";".join([
        "from worktrack import cli",
        "import itertools",
        f"ids={ids_!r}",
        "[cli.main(['note', ids[n % 3], 'n%d' % n]) for n in itertools.count()]",
    ])
    import subprocess, sys
    p = subprocess.Popen([sys.executable, "-c", script], cwd=wk.root, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL)
    time.sleep(1.5)
    p.send_signal(signal.SIGKILL)
    p.wait()
    wk("fsck", "--repair")
    assert wk("fsck").code == 0
    for i in ids_:
        assert wk("show", i).code == 0
    assert wk("note", ids_[0], "after kill").code == 0
