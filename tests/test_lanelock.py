"""FORMAT 15.12: claims on different groups cannot both take a lane's last slot."""
from conftest import new


def test_two_concurrent_claims_one_slot(wk, repo):
    a = new(wk, "alpha", "--group", "g1")
    b = new(wk, "beta", "--group", "g2")
    assert wk("alloc", a, "--lane", "L").code == 0
    assert wk("alloc", b, "--lane", "L").code == 0
    env = {"WK_STORE": str(wk.store)}
    p1 = wk.proc("claim", a, "--lane", "L", "--as", "x", env=env)
    p2 = wk.proc("claim", b, "--lane", "L", "--as", "y", env=env)
    codes = sorted([(p.communicate(timeout=60), p.returncode)[1] for p in (p1, p2)])
    assert codes == [0, 5]
    assert not (wk.store / "lanes.lock").exists()


def test_lane_lock_released_after_refusal(wk):
    a = new(wk, "alpha")
    assert wk("claim", a, "--lane", "L").code == 0
    b = new(wk, "beta", "--group", "g2")
    assert wk("claim", b, "--lane", "L").code == 5
    assert not (wk.store / "lanes.lock").exists()
