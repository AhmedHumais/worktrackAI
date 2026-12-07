"""Group fork guard (docs/FORMAT.md 15.18): a new group that would fork or shadow an existing one is refused."""
from conftest import new


def _fork(wk):
    new(wk, "a", "-g", "k3/deliver")
    new(wk, "b", "-g", "k3/predict")


def test_new_refuses_prefix_parent(repo, wk):
    _fork(wk)
    r = wk("new", "x", "-g", "k3")
    assert r.code != 0 and "k3/deliver" in r.err and "--new-group" in r.err
    assert not (wk.store / "groups" / "k3.md").exists()


def test_new_group_flag_allows(repo, wk):
    _fork(wk)
    assert wk("new", "x", "-g", "k3", "--new-group").code == 0
    assert (wk.store / "groups" / "k3.md").exists()


def test_existing_group_never_refused(repo, wk):
    _fork(wk)
    assert wk("new", "x", "-g", "k3/deliver").code == 0


def test_nesting_under_flat_group_allowed(repo, wk):
    new(wk, "a", "-g", "flat")
    assert wk("new", "x", "-g", "flat/child").code == 0


def test_near_form_sibling_refused(repo, wk):
    new(wk, "a", "-g", "k-3")
    r = wk("new", "x", "-g", "k3")
    assert r.code != 0 and "k-3" in r.err


def test_mv_and_split_guarded(repo, wk):
    _fork(wk)
    cid = new(wk, "m", "-g", "other")
    assert wk("mv", cid, "k3").code != 0
    assert wk("mv", cid, "k3", "--new-group").code == 0
    cid2 = new(wk, "s", "-g", "other")
    assert wk("split", "other", "k3x/..", "--ids", cid2).code != 0  # bad name still refused
    new(wk, "n", "-g", "q/one")
    assert wk("split", "other", "q", "--ids", cid2).code != 0
    assert wk("split", "other", "q", "--ids", cid2, "--new-group").code == 0


def test_import_group_guarded(repo, wk, tmp_path):
    _fork(wk)
    p = tmp_path / "i.csv"
    p.write_text("Name\nitem\n")
    assert wk("import", str(p), "--map", "Name=title", "-g", "k3").code != 0
    assert wk("import", str(p), "--map", "Name=title", "-g", "k3", "--new-group").code == 0
