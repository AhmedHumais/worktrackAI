"""config.toml: project settings and budgets. Python 3.11+ reads it with tomllib; on 3.10 a small
parser covers the subset wk writes (tables, strings, numbers, booleans, string arrays)."""
import re

try:
    import tomllib as _toml
except ImportError:  # Python 3.10
    _toml = None

DEFAULTS = {
    "project": {"name": "project", "prefix": "wk", "id_min_len": 6, "default_group": "inbox", "format": 1},
    "kinds": {
        "items": ["work", "bug", "finding", "epic", "goal", "chore"],
        "registers": ["question", "limit", "fact", "decision", "standing"],
    },
    "sections": {
        "idea": ["Abstract", "Value", "Open questions", "Caveats"],
        "hypothesis": ["Claim", "Prediction", "Kill criterion", "Caveats", "Evidence"],
        "experiment": ["Method", "Result"],
        "finding": ["Result", "Caveats", "Implications"],
        "evidence": ["Result", "Caveats", "Notes"],
        "question": ["Caveats"],
        "*": ["Caveats"],
    },
    "scoring": {"formula": "ice"},
    "portfolio": {"explore_share": 0.2, "resurface_days": 14},
    "budgets": {
        "worklist_lines": 600, "queue_lines": 100, "group_cards": 40, "group_kb": 60, "card_tokens": 1500,
        "summary_lines": 8, "resume_lines": 15, "log_entries": 10, "brief_tokens": 4000,
        "section_lines": 12, "evidence_entries": 20, "tree_lines": 60, "index_lines": 150,
        "context_siblings": 5,
    },
    "claims": {"lease_hours": 2, "stale_hours": 4},
    "lanes": {"default_wip": 1},
    "git": {"mode": "own", "autocommit": True, "autopush": False, "integration_target": "main"},
}

PROFILES = {
    "software": ["work", "bug", "finding", "epic", "goal", "chore"],
    "research": ["goal", "idea", "question", "hypothesis", "experiment", "finding", "chore"],
    "both": ["work", "bug", "epic", "goal", "chore", "idea", "question", "hypothesis", "experiment", "finding"],
}
REGISTERS = ["question", "limit", "fact", "decision", "standing"]
FORMAT_LINE = "format = 2                  # store format; `wk fsck --repair` migrates older stores"

# Tables a format-1 store gains on migration (appended to config.toml when missing; nothing is changed).
V2_TABLES = """
[sections]                  # sections a kind's card may have besides Summary/Close when/Resume/Log/Links
idea = ["Abstract", "Value", "Open questions", "Caveats"]
hypothesis = ["Claim", "Prediction", "Kill criterion", "Caveats", "Evidence"]
experiment = ["Method", "Result"]
finding = ["Result", "Caveats", "Implications"]
evidence = ["Result", "Caveats", "Notes"]
question = ["Caveats"]
"*" = ["Caveats"]           # every other kind

[scoring]
formula = "ice"             # ice | rice | wsjf | an expression over value, odds, cost, info (advice only)

[portfolio]
explore_share = 0.2         # target share of explore items among active + queued
resurface_days = 14         # options with info >= 4 untouched this long show in `wk now`
"""

TEMPLATE = """# worktrack store configuration (see docs/FORMAT.md)
[project]
name = "{name}"
prefix = "{prefix}"        # ids look like {prefix}-7k2qf3
id_min_len = 6
default_group = "inbox"     # new items land here unless --group is given
""" + FORMAT_LINE + """

[kinds]
items = {items}
registers = ["question", "limit", "fact", "decision", "standing"]   # live in registers/<kind>/<area>.md; an item kind of the same name wins, `wk new --register` forces the register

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
section_lines = 12          # every kind section except Evidence
evidence_entries = 20       # Evidence keeps its last N lines; older ones stay in the journal
tree_lines = 60             # wk tree output
context_siblings = 5        # sibling lines in wk context <id> (nearest by rank; the rest behind more:)

[claims]
lease_hours = 2
stale_hours = 4             # a claimed card with no event for this long is stale

[lanes]
default_wip = 1             # active items per lane; set a lane's own limit with: <lane> = N

[git]
mode = "{mode}"             # own: .works is its own repository; embedded: tracked by the code repository
autocommit = {autocommit}
# autopush = false         # true: push the store branch after each autocommit (never blocks a write)
integration_target = "main"  # branch that queued items merge into (wk merged)
""" + V2_TABLES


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
            (cur if cur is not None else data)[k.strip().strip('"')] = _value(v)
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


def render(name, prefix, mode="own", profile="both", autocommit=None, code_root=None):
    items = "[" + ", ".join(f'"{k}"' for k in PROFILES[profile]) + "]"
    ac = (mode == "own") if autocommit is None else autocommit
    text = TEMPLATE.format(name=name, prefix=prefix, mode=mode, items=items, autocommit="true" if ac else "false")
    if code_root:  # a store outside the code repository (FORMAT 15.15)
        esc = code_root.replace("\\", "\\\\").replace('"', '\\"')
        text = text.replace(FORMAT_LINE, FORMAT_LINE + f'\ncode_root = "{esc}"   # the code repository (refs, branches)', 1)
    return text


def section_names(cfg, kind):
    """Kind sections allowed on a card of this kind (besides the standard ones)."""
    secs = cfg.get("sections", {})
    return list(secs.get(kind, secs.get("*", [])))


def migrate_text(text):
    """config.toml text of a format-1 store -> format 2: add the format line and the missing tables.
    Existing lines are never changed. Returns the new text (equal to the input when nothing is missing)."""
    lines = text.split("\n")
    if not any(re.match(r"\s*format\s*=", ln) for ln in lines):
        for i, ln in enumerate(lines):
            if ln.strip() == "[project]":
                j = i + 1
                while j < len(lines) and lines[j].strip() and not lines[j].lstrip().startswith("["):
                    j += 1
                lines.insert(j, FORMAT_LINE)
                break
        else:
            lines = ["[project]", FORMAT_LINE, ""] + lines
    out = "\n".join(lines)
    have = set(re.findall(r"^\[([a-z_]+)\]", out, re.M))
    for block in V2_TABLES.strip("\n").split("\n\n"):
        name = re.match(r"\[([a-z_]+)\]", block).group(1)
        if name not in have:
            out = out.rstrip("\n") + "\n\n" + block + "\n"
    return out
