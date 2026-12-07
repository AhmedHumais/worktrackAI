"""config.toml: project settings and budgets. Python 3.11+ reads it with tomllib; on 3.10 a small
parser covers the subset wk writes (tables, strings, numbers, booleans, string arrays)."""
import re

try:
    import tomllib as _toml
except ImportError:  # Python 3.10
    _toml = None

DEFAULTS = {
    "project": {"name": "project", "prefix": "wk", "id_min_len": 6, "default_group": "inbox"},
    "kinds": {
        "items": ["work", "bug", "finding", "epic", "goal", "chore"],
        "registers": ["question", "limit", "fact", "decision", "standing"],
    },
    "budgets": {
        "worklist_lines": 600, "queue_lines": 100, "group_cards": 40, "group_kb": 60, "card_tokens": 1500,
        "summary_lines": 8, "resume_lines": 15, "log_entries": 10, "brief_tokens": 4000,
    },
    "claims": {"lease_hours": 2, "stale_hours": 4},
    "lanes": {"default_wip": 1},
    "git": {"mode": "own", "autocommit": True, "integration_target": "main"},
}

TEMPLATE = """# worktrack store configuration (see docs/FORMAT.md)
[project]
name = "{name}"
prefix = "{prefix}"        # ids look like {prefix}-7k2qf3
id_min_len = 6
default_group = "inbox"     # new items land here unless --group is given

[kinds]
items = ["work", "bug", "finding", "epic", "goal", "chore"]
registers = ["question", "limit", "fact", "decision", "standing"]   # live in registers/<kind>/<area>.md

[budgets]
worklist_lines = 600        # WORKLIST.md lines before `wk now` warns
queue_lines = 100           # QUEUE entries shown in WORKLIST.md
group_cards = 40            # live cards per group file before a split is proposed
group_kb = 60
card_tokens = 1500          # one live card (tokens = characters / 4)
summary_lines = 8
resume_lines = 15
log_entries = 10            # older entries stay in the journal
brief_tokens = 4000

[claims]
lease_hours = 2
stale_hours = 4             # a claimed card with no event for this long is stale

[lanes]
default_wip = 1             # active items per lane; set a lane's own limit with: <lane> = N

[git]
mode = "{mode}"             # own: .works is its own repository; embedded: tracked by the code repository
autocommit = {autocommit}
integration_target = "main"  # branch that queued items merge into (wk merged)
"""


def _value(v):
    v = v.strip()
    if v.startswith('"'):
        m = re.match(r'"((?:[^"\\]|\\.)*)"', v)
        return bytes(m.group(1), "utf-8").decode("unicode_escape")
    if v.startswith("["):
        return [_value(x) for x in re.findall(r'"(?:[^"\\]|\\.)*"|[^,\[\]\s]+', v)]
    if v in ("true", "false"):
        return v == "true"
    try:
        return int(v)
    except ValueError:
        return float(v)


def _strip_comment(line):
    out, q = [], False
    for ch in line:
        if ch == '"':
            q = not q
        if ch == "#" and not q:
            break
        out.append(ch)
    return "".join(out).strip()


def parse_toml_subset(text):
    data, cur = {}, None
    for raw in text.splitlines():
        line = _strip_comment(raw)
        if not line:
            continue
        if line.startswith("["):
            cur = data.setdefault(line.strip("[] "), {})
        else:
            k, v = line.split("=", 1)
            (cur if cur is not None else data)[k.strip()] = _value(v)
    return data


def loads(text):
    return _toml.loads(text) if _toml else parse_toml_subset(text)


def load(path):
    with open(path, encoding="utf-8") as f:
        user = loads(f.read())
    cfg = {k: dict(v) for k, v in DEFAULTS.items()}
    b = user.get("budgets", {})
    if "works_lines" in b and "worklist_lines" not in b:  # phase-1 name
        b["worklist_lines"] = b.pop("works_lines")
    for k, v in user.items():
        if isinstance(v, dict):
            cfg.setdefault(k, {}).update(v)
        else:
            cfg[k] = v
    return cfg


def render(name, prefix, mode="own"):
    return TEMPLATE.format(name=name, prefix=prefix, mode=mode,
                           autocommit="true" if mode == "own" else "false")
