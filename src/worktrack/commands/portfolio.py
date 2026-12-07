"""portfolio commands (see docs/FORMAT.md 15.8): wk portfolio, and the Resurface section of wk now."""
import datetime as _dt

from ..cmdutil import emit
from ..store import Store, row_l0
from ..util import parse_ts

MODES = ("explore", "exploit")
TOLERANCE = 0.05  # advice when the explore share is more than 5 points off the target


def _mode(row):
    return row.get("mode") if row.get("mode") in MODES else "unset"


def cmd_portfolio(args):
    st = Store.discover()
    target = float(st.cfg["portfolio"]["explore_share"])
    counts = {"explore": 0, "exploit": 0, "unset": 0}
    for r in st.all_rows().values():
        if r["state"] in ("active", "open"):
            counts[_mode(r)] += 1
    total = sum(counts.values())
    share = counts["explore"] / total if total else 0.0
    data = {"explore": counts["explore"], "exploit": counts["exploit"], "unset": counts["unset"],
            "total": total, "share": share, "target": target}
    lines = [f"explore {counts['explore']}/{total} ({share:.0%}, target {target:.0%})",
             f"exploit {counts['exploit']}/{total}",
             f"unset {counts['unset']}/{total}"]
    if total and abs(share - target) > TOLERANCE:
        if share < target:
            lines.append(f"advice: explore share {share:.0%} is below the target {target:.0%}; "
                         "consider exploring (wk score --mode explore)")
        else:
            lines.append(f"advice: explore share {share:.0%} is above the target {target:.0%}; "
                         "consider exploiting (wk score --mode exploit)")
    emit(args, data, "\n".join(lines))


def now_sections(st, rows, t):
    """Options with info >= 4 untouched for resurface_days (json key resurface_options)."""
    days = int(st.cfg["portfolio"]["resurface_days"])
    cutoff = t - _dt.timedelta(days=days)
    items, lines = [], []
    for r in sorted(rows.values(), key=lambda r: (r["updated"], r["id"])):
        if r["state"] != "option" or not r["updated"]:
            continue
        try:
            info = int(r["info"])
        except (TypeError, ValueError):
            continue  # empty or non-numeric info: not resurfaced
        if info < 4 or parse_ts(r["updated"]) >= cutoff:
            continue
        items.append({"id": r["id"], "title": r["title"], "info": info, "updated": r["updated"]})
        lines.append(row_l0(r))
    return [("Resurface (untouched options)", "resurface_options", items, lines)]


def register(add):
    add("portfolio", cmd_portfolio, "count active and open items by mode against the explore target")
