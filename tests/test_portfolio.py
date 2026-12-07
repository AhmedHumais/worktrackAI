"""wk portfolio and the Resurface section of wk now (docs/FORMAT.md 15.8)."""
from conftest import new
from worktrack.commands import portfolio as mod
from worktrack.store import Store, row_l0
from worktrack.util import now


def _set(st, cid, **fields):
    key = st.group_of(cid)
    with st.write([key], "score") as tx:
        card = tx.card(cid)
        card.fields.update(fields)
        tx.put(card)


def _portfolio(wk, mode_of, state="open"):
    """Create one item per entry of mode_of (None = unset) and move it to `state`."""
    ids = []
    for i, mode in enumerate(mode_of):
        cid = new(wk, f"item {i}")
        st = Store.discover()
        _set(st, cid, state=state, **({"mode": mode} if mode else {}))
        ids.append(cid)
    return ids


def test_portfolio_counts_and_text(wk):
    _portfolio(wk, ["explore", "explore"] + ["exploit"] * 7 + [None])
    r = wk("portfolio")
    assert r.code == 0, r
    lines = r.out.strip().splitlines()
    assert lines[0] == "explore 2/10 (20%, target 20%)"
    assert lines[1] == "exploit 7/10"
    assert lines[2] == "unset 1/10"
    assert len(lines) == 3  # on target: no advice


def test_portfolio_json(wk):
    _portfolio(wk, ["explore", "exploit", None])
    code, data = wk.j("portfolio")
    assert code == 0
    assert (data["explore"], data["exploit"], data["unset"], data["total"]) == (1, 1, 1, 3)
    assert abs(data["share"] - 1 / 3) < 1e-9
    assert data["target"] == 0.2


def test_portfolio_counts_only_active_and_open(wk):
    _portfolio(wk, ["explore"], state="open")
    _portfolio(wk, ["explore"], state="active")
    _portfolio(wk, ["explore"], state="parked")
    _portfolio(wk, ["exploit"], state="option")
    code, data = wk.j("portfolio")
    assert (data["explore"], data["exploit"], data["total"]) == (2, 0, 2)


def test_portfolio_advice_when_off_target(wk):
    _portfolio(wk, ["exploit"] * 4)
    r = wk("portfolio")
    assert r.out.strip().splitlines()[-1].startswith("advice: explore share 0% is below the target 20%")
    _portfolio(wk, ["explore"] * 10)  # 10/14 = 71%, far above target
    r = wk("portfolio")
    assert r.out.strip().splitlines()[-1].startswith("advice: explore share 71% is above the target 20%")


def test_portfolio_empty_has_no_advice(wk):
    r = wk("portfolio")
    assert r.code == 0
    assert "advice" not in r.out
    assert r.out.strip().splitlines()[0] == "explore 0/0 (0%, target 20%)"


def test_resurface_options(wk, monkeypatch):
    monkeypatch.setenv("WK_NOW", "2030-01-01T10:00:00Z")
    old = new(wk, "old strong option", "--option")
    weak = new(wk, "old weak option", "--option")
    st = Store.discover()
    _set(st, old, info="4")
    _set(st, weak, info="2")
    monkeypatch.setenv("WK_NOW", "2030-01-15T10:00:00Z")
    fresh = new(wk, "fresh strong option", "--option")  # 5 days before the check: not resurfaced
    _set(Store.discover(), fresh, info="5")
    monkeypatch.setenv("WK_NOW", "2030-01-20T10:00:00Z")  # old is 19 days untouched, cutoff is 14
    st = Store.discover()
    sections = mod.now_sections(st, st.all_rows(), now())
    assert len(sections) == 1
    title, jkey, items, lines = sections[0]
    assert title == "Resurface (untouched options)" and jkey == "resurface_options"
    assert [i["id"] for i in items] == [old]
    assert items[0]["info"] == 4 and items[0]["updated"] == "2030-01-01T10:00:00Z"
    assert lines == [row_l0(st.all_rows()[old])]


def test_resurface_skips_empty_info_and_recent(wk, monkeypatch):
    monkeypatch.setenv("WK_NOW", "2030-01-01T10:00:00Z")
    cid = new(wk, "no info", "--option")
    st = Store.discover()
    monkeypatch.setenv("WK_NOW", "2030-03-01T10:00:00Z")
    assert mod.now_sections(Store.discover(), Store.discover().all_rows(), now())[0][2] == []
    _set(Store.discover(), cid, info="4")  # now updated at 2030-03-01: recent, not resurfaced
    assert mod.now_sections(Store.discover(), Store.discover().all_rows(), now())[0][2] == []


def test_wk_now_includes_resurface_section(wk, monkeypatch):
    monkeypatch.setenv("WK_NOW", "2030-01-01T10:00:00Z")
    cid = new(wk, "stale strong option", "--option")
    _set(Store.discover(), cid, info="4")
    monkeypatch.setenv("WK_NOW", "2030-02-01T10:00:00Z")
    code, data = wk.j("now")
    assert code == 0
    assert [i["id"] for i in data["resurface_options"]] == [cid]
