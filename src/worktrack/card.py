"""Cards: the detail record of one item, and the group files that hold them.

A card is a block of Markdown:

    ## <id> · <title>
    state: open · kind: work · rank: 0001024 · rev: 3 · hash: 1a2b3c4d     <- structured lines
    ...
    ### Summary / ### Close when / ### Resume / ### Log / ### Links           <- sections
    <!-- /<id> -->                                                           <- end sentinel

Structured lines (and the Close when checklist) change only through `wk`; their hash is stored on the
first line, so a hand edit is detected. The other sections are free text.
"""
import copy
import json
import re

from .util import sha

SECTIONS = ["Summary", "Close when", "Resume", "Log", "Links"]
FREE_SECTIONS = ["Summary", "Resume", "Log", "Links"]
LAYOUT = [
    ["state", "kind", "class", "mode", "rank", "rev", "hash"],
    ["parent", "blocked-by"],
    ["lane", "claim", "since", "active", "lease"],
    ["worktree", "branch", "prev-worktree"],
    ["resurface", "reason", "waits-on", "parked"],
    ["verdict", "confidence", "evidence", "review-due"],
    ["etype", "targets", "series", "baseline", "supersedes"],
    ["metrics"],
    ["criterion"],
    ["conditions"],
    ["method", "script"],
    ["artifact"],
    ["value", "odds", "cost", "info"],
    ["closed", "by", "proof", "proof-checked", "archived"],
    ["learned"],
    ["source", "aliases"],
    ["refs"],
    ["related"],
    ["created", "updated", "resumed"],
]
KNOWN = [k for line in LAYOUT for k in line]
# option and shelved are the pool (upstream of the commitment point): live, never in WORKLIST.md.
POOL_STATES = ["option", "shelved"]
LIVE_STATES = ["open", "active", "review", "pending-merge", "parked", "blocked", "regressed"] + POOL_STATES
CLOSED_STATES = ["done", "dropped", "superseded", "duplicate"]
RECORD_STATE = "record"  # evidence records (FORMAT 15.13): append-only, never live, never closed
SEP = " · "
HEAD_RX = re.compile(r"^## (\S+) · (.*)$")
WHEN_RX = re.compile(r"^- \[( |x)\] (.*?)(?: \(proof: (.+)\))?$")


class FormatError(ValueError):
    pass


def sentinel(cid):
    return f"<!-- /{cid} -->"


def clean(v):
    """Values of structured lines are one line and never contain the field separator."""
    return " ".join(str(v).replace(SEP, " - ").split())


class Card:
    def __init__(self, cid, title="", fields=None, sections=None, when=None, extra=None):
        self.id = cid
        self.title = title
        self.fields = dict(fields or {})
        self.sections = {s: "" for s in FREE_SECTIONS}
        self.sections.update(sections or {})
        self.when = list(when or [])  # [checked(bool), text, proof or ""]
        self.extra = list(extra or [])  # unknown "### X" sections kept as (name, text)

    def copy(self):
        return copy.deepcopy(self)

    # --- derived -----------------------------------------------------------------
    @property
    def state(self):
        return self.fields.get("state", "open")

    @property
    def rev(self):
        return int(self.fields.get("rev", "0") or 0)

    @property
    def live(self):
        return self.state not in CLOSED_STATES and self.state != RECORD_STATE

    def struct_hash(self):
        f = {k: v for k, v in self.fields.items() if k != "hash"}
        return sha(json.dumps({"t": self.title, "f": f, "w": self.when}, sort_keys=True))

    def section_map(self):
        """{section name: text} for every free-text section: the standard ones, then the others in order."""
        out = {s: self.sections.get(s, "") for s in FREE_SECTIONS}
        for name, text in self.extra:
            out[name] = text
        return out

    def section_hashes(self):
        return "|".join(f"{name}={sha(text, 6)}" for name, text in self.section_map().items())

    def get_section(self, name):
        if name in FREE_SECTIONS:
            return self.sections.get(name, "")
        for n, text in self.extra:
            if n == name:
                return text
        return ""

    def set_section(self, name, text):
        """Set a section; an empty text removes a non-standard section."""
        if name in FREE_SECTIONS:
            self.sections[name] = text
            return
        for i, (n, _) in enumerate(self.extra):
            if n == name:
                if text:
                    self.extra[i] = (name, text)
                else:
                    del self.extra[i]
                return
        if text:
            self.extra.append((name, text))

    # --- render / parse ------------------------------------------------------------
    def struct_lines(self):
        out = []
        for keys in LAYOUT:
            parts = [f"{k}: {clean(self.fields[k])}" for k in keys if self.fields.get(k) not in (None, "")]
            if parts:
                out.append(SEP.join(parts))
        for k, v in self.fields.items():
            if k not in KNOWN and v not in (None, ""):
                out.append(f"{k}: {clean(v)}")
        return out

    def render(self):
        lines = [f"## {self.id} · {clean(self.title)}"] + self.struct_lines()
        for s in SECTIONS:
            lines.append(f"### {s}")
            if s == "Close when":
                for checked, text, proof in self.when:
                    tail = f" (proof: {clean(proof)})" if proof else ""
                    lines.append(f"- [{'x' if checked else ' '}] {clean(text)}{tail}")
            elif self.sections.get(s):
                lines.extend(self.sections[s].split("\n"))
        for name, text in self.extra:
            lines.append(f"### {name}")
            if text:
                lines.extend(text.split("\n"))
        lines.append(sentinel(self.id))
        return "\n".join(lines) + "\n"

    @classmethod
    def parse(cls, lines):
        m = HEAD_RX.match(lines[0])
        if not m:
            raise FormatError(f"bad card heading: {lines[0]!r}")
        card = cls(m.group(1), m.group(2))
        i = 1
        while i < len(lines) and not lines[i].startswith("### ") and lines[i] != sentinel(card.id):
            line = lines[i].strip()
            if line:
                for part in line.split(SEP):
                    if ": " not in part and not part.endswith(":"):
                        raise FormatError(f"{card.id}: structured line not 'key: value': {line!r}")
                    k, _, v = part.partition(":")
                    card.fields[k.strip()] = v.strip()
            i += 1
        cur, buf = None, []

        def flush():
            if cur is None:
                return
            text = "\n".join(buf).strip("\n")
            if cur == "Close when":
                for ln in text.split("\n"):
                    if not ln.strip():
                        continue
                    w = WHEN_RX.match(ln.strip())
                    if not w:
                        raise FormatError(f"{card.id}: Close when line is not '- [ ] text': {ln!r}")
                    card.when.append([w.group(1) == "x", w.group(2), w.group(3) or ""])
            elif cur in FREE_SECTIONS:
                card.sections[cur] = text
            else:
                card.extra.append((cur, text))

        for line in lines[i:]:
            if line == sentinel(card.id):
                break
            if line.startswith("### "):
                flush()
                cur, buf = line[4:].strip(), []
            else:
                buf.append(line)
        flush()
        return card

    # --- tiers -------------------------------------------------------------------
    def l0(self):
        """One line, as in WORKLIST.md: state, id, title, kind and the claim or resurface trigger."""
        f = self.fields
        s = f"- [{self.state}]  {self.id}  {clean(self.title)}{SEP}{f.get('kind', 'work')}"
        if f.get("claim"):
            s += f"{SEP}claim {f['claim']}" + (f" until {f['lease'][11:16]}" if f.get("lease") else "")
        if self.state in ("parked", "blocked") and f.get("resurface"):
            s += f"{SEP}until {f['resurface']}"
        if not self.live:
            s += f"{SEP}closed {f.get('closed', '')[:10]}"
        return s

    def l1(self):
        """Card head: heading, structured lines, first Summary line, next step."""
        lines = [f"## {self.id} · {self.title}"] + self.struct_lines()
        summ = self.sections.get("Summary", "").strip().split("\n")[0]
        if summ:
            lines.append(f"summary: {summ}")
        nxt = self.sections.get("Resume", "").strip().split("\n")[0]
        if nxt:
            lines.append(f"next: {nxt}")
        open_when = sum(1 for w in self.when if not w[0])
        if self.when:
            lines.append(f"close-when: {len(self.when) - open_when}/{len(self.when)} proven")
        return "\n".join(lines) + "\n"


def apply_event(card, ev, log_keep=10):
    """Apply one journal event to a card (None for `new`) and return the new card. Live writes and the
    journal replay in `wk fsck` both go through this function, so they cannot drift apart."""
    c = Card(ev["id"]) if card is None else card.copy()
    if ev.get("reset"):  # shrink on close / restore on reopen: the event carries every section
        c.sections = {s: "" for s in FREE_SECTIONS}
        c.extra, c.when = [], []
    if "title" in ev:
        c.title = ev["title"]
    c.fields = {k: str(v) for k, v in ev["fields"].items()}
    for s, text in (ev.get("sections") or {}).items():
        c.set_section(s, text)
    if "when" in ev:
        c.when = [list(w) for w in ev["when"]]
    if ev.get("log"):
        entries = [x for x in c.sections.get("Log", "").split("\n") if x.strip()]
        entries.append(ev["log"])
        c.sections["Log"] = "\n".join(entries[-log_keep:])
    c.fields["hash"] = c.struct_hash()
    return c


class GroupFile:
    """One group (or register) file: a header and the cards in file order, with their line ranges."""

    def __init__(self, key, header, cards, errors=None):
        self.key, self.header, self.cards, self.errors = key, header, cards, errors or []
        self.ranges = {}

    @classmethod
    def parse(cls, key, text):
        lines = text.split("\n")
        if lines and lines[-1] == "":
            lines.pop()
        header, cards, errors, ranges = [], [], [], {}
        i = 0
        while i < len(lines) and not lines[i].startswith("## "):
            header.append(lines[i])
            i += 1
        while i < len(lines):
            if not lines[i].startswith("## "):
                if lines[i].strip():
                    errors.append(f"line {i + 1}: text outside a card")
                i += 1
                continue
            m = HEAD_RX.match(lines[i])
            cid = m.group(1) if m else None
            j = i + 1
            while j < len(lines) and not (cid and lines[j] == sentinel(cid)) and not lines[j].startswith("## "):
                j += 1
            if j >= len(lines) or lines[j] != sentinel(cid or ""):
                errors.append(f"line {i + 1}: card {cid} has no end sentinel")
                end = j - 1
            else:
                end = j
            try:
                card = Card.parse(lines[i:end + 1])
                cards.append(card)
                ranges[card.id] = (i + 1, end + 1)
            except FormatError as e:
                errors.append(f"line {i + 1}: {e}")
            i = end + 1
        g = cls(key, header, cards, errors)
        g.ranges = ranges
        return g

    def render(self):
        out = list(self.header) or [f"# {self.key}", ""]
        while out and out[-1] == "":
            out.pop()
        lines = out + [""]
        self.ranges = {}
        for c in self.cards:
            start = len(lines) + 1
            block = c.render().rstrip("\n").split("\n")
            lines.extend(block)
            self.ranges[c.id] = (start, len(lines))
            lines.append("")
        return "\n".join(lines)

    def get(self, cid):
        for c in self.cards:
            if c.id == cid:
                return c
        return None
