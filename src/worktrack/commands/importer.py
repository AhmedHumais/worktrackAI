"""importer commands (see docs/FORMAT.md 15.10): wk import <file.csv|file.md> --map "col=field,...".

The first table of a Markdown file, or the CSV rows under the header row, become items. Each item
gets `source: <file basename>#<row id>`; a row whose source already exists is skipped, so a re-run
creates nothing twice. Every row is checked before anything is written: one bad row refuses the whole
import and names its row number."""
import csv
import os
import re

from .. import config, ids
from ..card import Card, clean
from ..cmdutil import emit
from ..store import Store, short_group
from ..util import NOT_FOUND, REFUSED, USAGE, WkError

# the evidence registry (FORMAT 15.13) is written by another module; without it an evidence import is refused
try:
    from .registry import create_record
except ImportError:
    create_record = None

SCORES = ("value", "odds", "cost", "info")
PLAIN = ("title", "summary", "kind", "parent", "class", "id", "mode")
EVIDENCE = ("etype", "targets", "metrics", "conditions", "method", "verdict", "series", "created", "criterion")
MODES = ("explore", "exploit")
SEP_CELL = re.compile(r"^:?-+:?$")
STANDARD_SECTIONS = ["Summary", "Resume", "Links"]  # as `wk note --section` allows them


def _parse_map(spec, header):
    """'col=field,...' -> [(column, field)]; the field is a plain field, a score or 'section:<Name>'."""
    pairs = []
    for part in spec.split(","):
        if not part.strip():
            continue
        if "=" not in part:
            raise WkError(f"bad --map entry '{part.strip()}'", code=USAGE,
                          fix='use --map "col=field,..." e.g. --map "Name=title,Score=value"')
        col, field = (x.strip() for x in part.split("=", 1))
        if col not in header:
            raise WkError(f"--map names column '{col}', not in the header", code=USAGE,
                          fix=f"use one of the columns: {', '.join(header)}")
        if not (field in PLAIN or field in EVIDENCE or field in SCORES or field.startswith("section:") and len(field) > 8):
            raise WkError(f"'{field}' is not a mappable field", code=USAGE,
                          fix="use title, summary, kind, parent, value, odds, cost, info, mode, class, id, section:<Name>; "
                              "for --kind evidence also etype, targets, metrics, conditions, method, verdict, series, created, criterion")
        pairs.append((col, field))
    targets = [f for _, f in pairs]
    if "title" not in targets:
        raise WkError("--map must map a column to title", code=USAGE, fix='add title=<column>, e.g. --map "Name=title"')
    dup = sorted({f for f in targets if targets.count(f) > 1})
    if dup:
        raise WkError(f"--map maps more than one column to {', '.join(dup)}", code=USAGE,
                      fix="map each field from one column only")
    return pairs


def _split_md_row(line):
    s = line.strip().replace("\\|", "\x00")
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|"):
        s = s[:-1]
    return [c.strip().replace("\x00", "|") for c in s.split("|")]


def _read_md(text):
    """Header and data rows of the first pipe table in the text."""
    lines = text.splitlines()
    for i in range(len(lines) - 1):
        if "|" not in lines[i] or "|" not in lines[i + 1]:
            continue
        sep = _split_md_row(lines[i + 1])
        if not sep or not all(SEP_CELL.match(c) for c in sep):
            continue
        header = _split_md_row(lines[i])
        rows = []
        for ln in lines[i + 2:]:
            if not ln.strip() or "|" not in ln:
                break
            rows.append(_split_md_row(ln))
        return header, rows
    raise WkError("no pipe table found in the Markdown file", code=USAGE,
                  fix="the file needs a table: a header row, a row of dashes, then the rows")


def _read_table(path):
    try:
        with open(path, encoding="utf-8", newline="") as f:
            text = f.read()
    except OSError as e:
        raise WkError(f"cannot read {path}: {e.strerror}", code=NOT_FOUND, fix="check the file path")
    low = path.lower()
    if low.endswith(".csv"):
        rows = [r for r in csv.reader(text.splitlines(True))]
        if not rows:
            raise WkError(f"{path} is empty", code=USAGE, fix="give a CSV file with a header row")
        header, body = [c.strip() for c in rows[0]], rows[1:]
    elif low.endswith((".md", ".markdown")):
        header, body = _read_md(text)
        header = [c.strip() for c in header]
    else:
        raise WkError("import reads a .csv or .md file", code=USAGE, fix="wk import <file.csv|file.md> --map ...")
    return header, body


def _rows(header, body, pairs):
    """[(row number, {field: value})] for the mapped columns; blank rows are skipped, numbering is kept."""
    idx = {c: i for i, c in enumerate(header)}
    out = []
    for n, cells in enumerate(body, 1):
        cells = [c.strip() for c in cells]
        if not any(cells):
            continue
        vals = {}
        for col, field in pairs:
            i = idx[col]
            vals[field] = cells[i] if i < len(cells) else ""
        out.append((n, vals))
    return out


def _score(n, field, raw):
    try:
        v = int(raw)
    except ValueError:
        v = 0
    if not 1 <= v <= 5:
        raise WkError(f"row {n}: {field} must be an integer 1-5, got '{raw}'", code=REFUSED,
                      fix=f"fix the {field} value in row {n} to 1-5 and run the import again")
    return str(v)


def cmd_import(args):
    st = Store.discover()
    cfg = st.cfg
    kinds = cfg["kinds"]
    header, body = _read_table(args.file)
    pairs = _parse_map(args.map, header)
    source_file = os.path.basename(args.file)
    rows = _rows(header, body, pairs)
    existing = {r.get("source") for r in st.all_rows().values() if r.get("source")}

    # 1. check every row before any write
    plan, ids_seen = [], set()
    for n, vals in rows:
        title = clean(vals.get("title", ""))
        if not title:
            raise WkError(f"row {n}: no title", code=REFUSED, fix=f"fill the title column in row {n}")
        rid = vals.get("id", "") or str(n)
        if rid in ids_seen:
            raise WkError(f"row {n}: row id '{rid}' appears twice", code=REFUSED,
                          fix="give each row a unique id column value")
        ids_seen.add(rid)
        kind = vals.get("kind", "") or args.kind
        if kind == "evidence":
            if create_record is None:
                raise WkError("evidence import needs the registry", code=REFUSED,
                              fix="import items of a normal kind, e.g. --kind work, or add the evidence registry first")
        elif kind not in kinds["items"] + kinds["registers"]:
            raise WkError(f"row {n}: unknown kind '{kind}'", code=USAGE,
                          fix=f"use one of: {', '.join(kinds['items'] + kinds['registers'])}")
        fields = {}
        for s in SCORES:
            if vals.get(s):
                fields[s] = _score(n, s, vals[s])
        if vals.get("mode"):
            if vals["mode"] not in MODES:
                raise WkError(f"row {n}: mode must be explore or exploit, got '{vals['mode']}'", code=REFUSED,
                              fix=f"fix the mode value in row {n} to explore or exploit")
            fields["mode"] = vals["mode"]
        if vals.get("class"):
            fields["class"] = clean(vals["class"])
        for k in EVIDENCE:
            if vals.get(k):
                if kind != "evidence":
                    raise WkError(f"row {n}: field '{k}' is only for --kind evidence", code=USAGE,
                                  fix="map it only when importing evidence records")
                fields[k] = vals[k].replace(";", ",") if k == "targets" else vals[k]
        if vals.get("parent"):
            st.group_of(vals["parent"])  # NOT_FOUND with a fix when the parent is unknown
            fields["parent"] = vals["parent"]
        sections = {}
        if vals.get("summary"):
            sections["Summary"] = vals["summary"]
        allowed = config.section_names(cfg, kind) + STANDARD_SECTIONS
        for field, text in vals.items():
            if field.startswith("section:") and text:
                name = field[len("section:"):]
                if name not in allowed:
                    raise WkError(f"row {n}: section '{name}' is not allowed for kind {kind}", code=REFUSED,
                                  fix=f"map a section from: {', '.join(allowed)}")
                sections[name] = text
        if kind == "evidence":
            key = None
        elif args.group:
            key = st.norm_group(args.group)
        elif kind not in kinds["items"]:
            key = st.register_key(kind, None)
        else:
            key = st.norm_group(cfg["project"]["default_group"])
        src = f"{source_file}#{rid}"
        plan.append({"row": n, "title": title, "kind": kind, "source": src, "key": key,
                     "fields": fields, "sections": sections, "id": rid})

    # 2. write: one transaction per group, new items only
    results = {}
    if not args.dry_run:
        by_key = {}
        for p in plan:
            if p["source"] not in existing and p["key"] is not None:
                by_key.setdefault(p["key"], []).append(p)
        for key, items in by_key.items():
            with st.write([key], "import") as tx:
                for p in items:
                    u, cid = ids.new_ulid_and_id(st.prefix,
                                                 st.all_ids() | {c.id for g in tx.groups.values() for c in g.cards},
                                                 cfg["project"]["id_min_len"])
                    card = Card(cid, p["title"])
                    card.fields.update({"state": args.state, "kind": p["kind"],
                                        "rank": st.next_rank(tx.groups[key]), "source": p["source"]})
                    card.fields.update(p["fields"])
                    for name, text in p["sections"].items():
                        card.set_section(name, text)
                    tx.put(card, op="import", group=key, new_ulid=u)
                    results[p["source"]] = (cid, short_group(key))
        for p in plan:
            if p["key"] is None and p["source"] not in existing:
                rec = create_record(st, p["title"], dict(p["fields"], source=p["source"]), p["sections"], auto=False)
                cid = rec if isinstance(rec, str) else rec.get("id", "") if isinstance(rec, dict) else getattr(rec, "id", "")
                results[p["source"]] = (cid, "registers")

    out, lines = [], []
    n_new = n_skip = 0
    for p in plan:
        dup = p["source"] in existing
        status = "skip" if dup else "new"
        cid = None
        if status == "new":
            n_new += 1
            if not args.dry_run:
                cid = results.get(p["source"], (None, None))[0]
        else:
            n_skip += 1
        out.append({"row": p["row"], "status": status, "id": cid, "source": p["source"], "title": p["title"],
                    "kind": p["kind"]})
        if args.dry_run or cid is None:
            lines.append(f"{status} {p['source']} {p['title']}")
        else:
            lines.append(f"{status} {cid} {p['source']} {p['title']}")
    emit(args, {"dry_run": args.dry_run, "new": n_new, "skip": n_skip, "rows": out},
         "\n".join(lines) if lines else "no rows to import")


def register(add):
    sp = add("import", cmd_import, "import rows of a CSV or Markdown table as items (source keeps re-runs idempotent)")
    sp.add_argument("file", help="a .csv file (header row) or a .md file (its first pipe table)")
    sp.add_argument("--map", required=True, dest="map",
                    help='"col=field,..."; fields: title (required) summary kind parent value odds cost info mode class id section:<Name>')
    sp.add_argument("--state", choices=["option", "open"], default="option", help="state of the new items (default option)")
    sp.add_argument("--group", "-g", help="group for every new item (default: the project's default group)")
    sp.add_argument("--kind", "-k", default="work", help="kind when the map has no kind column (default work)")
    sp.add_argument("--dry-run", action="store_true", help="print what would be created or skipped; write nothing")
