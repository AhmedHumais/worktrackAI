# worktrack formats (phase 1)

The exact on-disk and command-line formats, derived from the code. Examples are synthetic (project
prefix `mp`). Format version: `.idx` header `wk-idx 1`, journal events `"v": 1`.

## 1. Store layout

```
.works/
  config.toml
  .gitignore                       *.lock  *.lock.*  *.tmp  *.idx  .index/
  WORKLIST.md                      generated; the live slice of the work tree
  groups/<path>.md                 cards; <path> is 1-4 segments, e.g. perf/startup
  groups/<path>.idx                sidecar index (gitignored cache)
  groups/<path>.md.lock            transient lock
  registers/<kind>/<area>.md       cards of a register kind (default area: general)
  registers/<kind>/<area>.idx
  journal/<YYYY-MM>/<writer>.jsonl
```

Group key: `groups/<path>` or `registers/<kind>/<area>`. Each segment matches `[a-z0-9][a-z0-9._-]*`.
Anything else is refused (exit 2). Item kinds go to `groups/<area>/inbox` (the `default_group`)
unless `-g` is given; register kinds go to `registers/<kind>/<area|general>`.

Discovery: `$WK_STORE`, else the nearest `.works/config.toml` at or above the working directory, else
the `.works` of the main checkout when run inside a linked git worktree.

Vocabulary: the **work tree** is `groups/` plus its cards (the full hierarchy; never "worktree", which
in git means a checkout); the **worklist** is the live slice only (`WORKLIST.md`); a **lane** is a
parallel stream, one per agent or session, with a WIP limit; the **integration queue** is the finished
branches waiting to merge.

Environment: `WK_STORE`, `WK_WRITER` (writer name; default `<host>-<checkout dir>-<4 hex of path
hash>`, lower-cased), `WK_SESSION` (default `pid<parent pid>`), `WK_AGENT` (default login name),
`WK_NOW` (ISO 8601 clock override), `WK_CRASH_AT` (fault injection), `WK_DEBUG` (re-raise internal
errors).

## 2. config.toml

Missing keys take the defaults; unknown tables are kept.

```toml
[project]
name = "project"          # shown in WORKLIST.md
prefix = "wk"             # [a-z][a-z0-9]{0,7}
id_min_len = 6
default_group = "inbox"

[kinds]
items = ["work", "bug", "finding", "epic", "goal", "chore"]
registers = ["question", "limit", "fact", "decision", "standing"]

[budgets]
worklist_lines = 600      # WORKLIST.md lines before wk now / wk check warn (old key works_lines still accepted)
queue_lines = 100         # QUEUE entries listed in WORKLIST.md, then a "... N more" line
group_cards = 40          # live cards per group file
group_kb = 60
card_tokens = 1500        # tokens = characters / 4
summary_lines = 8         # enforced on write
resume_lines = 15         # enforced on write
log_entries = 10
brief_tokens = 4000       # reserved (wk brief is not in phase 1)

[claims]
lease_hours = 2
stale_hours = 4

[lanes]
default_wip = 1           # active items per lane
# <lane> = N              # a lane's own WIP limit

[git]
mode = "own"              # "own" or "embedded"
autocommit = true         # init writes false for embedded
```

## 3. Ids

`<prefix>-<code>`, e.g. `mp-7k2qf3`. A ULID is drawn (26 Crockford base32 characters: 10 time, 16
random). `code` is the last `n` characters of the **random part**, lower-cased, with `n` starting at
`id_min_len` (6). If `<prefix>-<code>` already exists in the store, `n` grows by one up to 16; if
all 16 collide, a new ULID is drawn. The alphabet is `0123456789abcdefghjkmnpqrstvwxyz`. The ULID is
recorded in the `new` event (`ulid`). An id never changes, also when the card moves.

## 4. Cards

```
## mp-7k2qf3 · Cache the config parse
state: active · kind: work · rank: 0001024 · rev: 3 · hash: 1a2b3c4d
parent: mp-9x1c4a
lane: agent1 · claim: agent1@host-proj-ab12 · since: 2026-01-10T09:00:00Z · active: 2026-01-10T09:20:00Z · lease: 2026-01-10T11:00:00Z
worktree: /work/proj-cache · branch: feat/mp-7k2qf3-cache
created: 2026-01-10T08:30:00Z · updated: 2026-01-10T09:00:00Z
### Summary
Startup spends 40% of its time parsing config.
### Close when
- [ ] startup under 200 ms on the sample project
- [x] parser bench recorded (proof: bench:run-31)
### Resume
Next: invalidate the cache on mtime in loader.load().
### Log
- 2026-01-10 09:00 claim (agent1)
### Links
- mp-4d8e2b
<!-- /mp-7k2qf3 -->
```

**Heading.** `## <id> · <title>` (regex `^## (\S+) · (.*)$`). The separator is the three characters
space, middle dot (U+00B7), space, written `SEP`.

**Structured lines.** Zero or more lines between the heading and the first `### `. Each line is
`key: value` parts joined by `SEP`. Values are one line and never contain `SEP` (it is replaced by
` - ` and whitespace is collapsed on write). The writer groups keys in this fixed layout and omits
empty ones:

| Line | Keys |
|---|---|
| 1 | `state`, `kind`, `class`, `rank`, `rev`, `hash` |
| 2 | `parent`, `blocked-by` |
| 3 | `lane`, `claim`, `since`, `active`, `lease` |
| 4 | `worktree`, `branch` |
| 5 | `resurface`, `reason`, `waits-on` |
| 6 | `closed`, `by`, `proof` |
| 7 | `learned` |
| 8 | `created`, `updated`, `resumed` |

Unknown keys are kept and rendered one per line after these. A part without `: ` is a format error.
Meaning: `claim` is `<agent>@<writer>`; `since`, `active`, `lease`, `closed`, `created`, `updated`,
`resumed` are UTC `YYYY-MM-DDTHH:MM:SSZ`; `parent` is an item id; `blocked-by` is a comma-separated
list of item ids; `lane` is the parallel stream the item belongs to; `worktree` is the git toplevel
of the claimant's checkout; `active` is the time of the owner's last write; `waits-on` is
`owner-word`, `gate` or `review` (integration queue only); `by` the id of the superseding or original
item; `proof` the stored proofs joined by `; `; `class` is free text. `rank` is a global fractional
key (a Decimal string with a 7-digit integer part, e.g. `0001024` or `0001024.5`), compared
numerically, one queue across all groups. `reason` is the **park reason** (`wk park --reason`); the
close reason is stored as the closed **state**.

**Sections.** Always rendered in this order, each as `### <Name>`: `Summary`, `Close when`, `Resume`,
`Log`, `Links`. Summary, Resume, Log, Links are free text (a hand edit is absorbed). Unknown
`### <Name>` sections are kept after `Links`. Budgets: Summary 8 lines and Resume 15 lines are
refused on write; Log keeps its last `log_entries` lines.

**Log lines** are `- <YYYY-MM-DD HH:MM> <op> (<agent>)[: <text>]` in UTC.

**Close when** lines: `- [ ] <text>` or `- [x] <text> (proof: <proof>)`. Regex
`^- \[( |x)\] (.*?)(?: \(proof: (.+)\))?$`. Criteria are numbered from 1 in order (`wk prove <id> N`).
The list is structured data: it is covered by the hash.

**Sentinel.** The last line of a card is `<!-- /<id> -->`. A card with no sentinel before the next
`## ` heading is a `format` error.

**Hash.** `hash` is the first 8 hex characters of the SHA-256 of the UTF-8 JSON
`{"t": <title>, "f": <fields except "hash">, "w": <close-when list>}`, serialised with sorted keys and
the default separators, where `f` maps every key (including `rev` and `updated`) to its string value
and `w` is the list of `[checked, text, proof]`. Sections are **not** covered. A mismatch on read
means a structured line was edited by hand.

**Rev.** `rev` is an integer that grows by one on every write of the card. `--if-rev N` fails with
exit 4 if the stored rev differs.

## 5. States, reasons, kinds

- Live: `open`, `active`, `review`, `pending-merge`, `parked`, `blocked`.
- Closed (the close reason is the state): `done`, `dropped`, `superseded`, `duplicate`.
- Close rules: `done` needs every close-when criterion proven and at least one `--proof`;
  `dropped` needs `--why`; `superseded` and `duplicate` need `--by <id>`. Closing removes `claim`,
  `since`, `active`, `lease`, `resurface`, `reason` and `waits-on`.
- Claim moves `open`, `parked`, `blocked` and `review` to `active`, sets `lane` (`--lane`, else the
  allocated lane, `WK_LANE`, or the agent name), `claim`, `since`, `active` and `lease` (default 2 h,
  `--lease 90m|2h|1d`), records `worktree` (the git toplevel) and the current git branch if it has a
  commit, and clears `resurface`, `reason` and `waits-on`. Any write by the owner refreshes `active`.
  Refusals: lane at its WIP limit (exit 5; fix `wk park ...`), a `blocked-by` item still live
  (exit 5), another active item with the same `worktree` and `branch` (exit 4).
- `wk submit <id> --waits-on owner-word|gate|review|none` moves the item to `review` (when
  `--waits-on review`) or `pending-merge`, records the branch, sets `waits-on` (unless `none`) and
  removes `claim`, `since`, `lease` and `active`, so the lane's WIP slot is free.
- `wk alloc <id> --lane L` (lead) sets `lane`; `wk reassign <id> --lane L --why <text>` (lead) sets
  `lane`, removes the claim fields and is journalled; `wk order <id> up|down|top|bottom` or
  `--before/--after <id>` changes `rank` (journalled).
- Kinds: those in `[kinds]`. Register kinds live in `registers/`.

## 6. Proofs

Given as `--proof <type>:<value>` (repeatable) or `wk prove <id> <n> <type>:<value>`. Stored form:

| Given | Stored | Check |
|---|---|---|
| `commit:<rev>` | `commit:<40-hex sha>` | rev resolves in the code repository |
| `trailer:<ref>` | `commit:<sha> via trailer` | first commit reachable from `<ref>` with a `Work: <id>` trailer for this item |
| `test:<file>` | `test:sha256:<16 hex>@<basename>` | file readable; hash of its bytes |
| `bench:<id>` | `bench:<id>` | none (recorded) |
| `unverified:<text>` | `unverified:<text, one line, at most 200 chars>` | none; shown as unverified |

An empty value or an unknown type is refused (exit 5). Several proofs are joined by `; ` in the
`proof` field. Ancestry on a target line is not checked in phase 1.

## 7. Resurface triggers

Set by `wk park --until <trigger>` (required unless `--blocked-by` is given), stored in `resurface`,
at most 120 characters.

| Trigger | Valid when | Due when |
|---|---|---|
| `date:YYYY-MM-DD` | a real date | that date (UTC) is today or past |
| `after:<id>` | the item exists | that item is closed |
| `event:<text>` | non-empty text | never automatically; a human or agent resolves it |

`wk park` also needs a Resume written since the claim (`resumed >= since`) or `--resume <text>`.
It sets `parked` (or `blocked` with `--blocked`) and removes `claim`, `since`, `lease` and `active`.
`--reason <text>` is stored in `reason` (at most 120 characters). `--blocked-by <ids>` stores the ids in
`blocked-by`, implies `blocked` and sets the trigger `after:<first id>`; every id must exist.

## 8. Group files

```
# groups/perf/startup

## mp-7k2qf3 · Cache the config parse
...
<!-- /mp-7k2qf3 -->

## mp-8m3rt1 · ...
```

Everything before the first `## ` heading is the header (default `# <group key>`). Cards follow,
separated by one blank line, in file order. Non-blank text outside a card is a `format` error. Line
ranges are 1-based and inclusive, from the heading to the sentinel, and are what every command
prints as `file:start-end`.

## 9. The .idx sidecar

`<group>.idx` next to the group file. Tab separated, UTF-8, one row per card in file order.

```
# wk-idx 1 size=<bytes> mtime=<ns> sha=<16 hex>
id	start	end	rev	state	kind	rank	hash	sechash	parent	claim	lease	resurface	closed	updated	since	branch	lane	worktree	blocked-by	waits-on	active	reason	next	title
mp-7k2qf3	3	22	3	active	work	0001024	1a2b3c4d	9f2a11,00aa00,...	mp-9x1c4a	...
```

- Line 1: `# wk-idx 1` plus `size` and `mtime` (nanoseconds) of the group file, and `sha` (first 16 hex of
  the SHA-256 of its text).
- Line 2: the column names above, in this order (`next` is the first line of the Resume).
- `start`, `end`: the card's line range. `sechash`: the first 6 hex of the SHA-256 of each free
  section (Summary, Resume, Log, Links), joined by `,`; a change with an unchanged `rev` means a hand
  edit of free text. Tabs inside values become spaces.
- Readers trust a sidecar only when `size` and `mtime` match the group file; otherwise they re-parse
  the group file. The sidecar is gitignored, never authoritative and rebuilt by `wk fsck --repair`.

## 10. WORKLIST.md

Generated; never edited. The worklist is the live slice of the work tree; closed items leave it at
once. Only item ids appear (no paths to cards). `wk list` (the bare `wk`) prints it, `wk list --lane L`
filters it.

```
# WORKLIST: <project name>
<!-- Generated by wk; do not edit. Read it with `wk list` (or `wk list --lane L`), not whole. -->

## ACTIVE
### lane agent1 (1/1)
- agent1 · mp-7k2qf3 · Cache the config parse · /work/proj-cache @ feat/mp-7k2qf3-cache · agent1@host-proj-ab12 · since 01-10 09:00 / last 01-10 09:20 · next: invalidate the cache on mtime

## QUEUE
1. mp-9x1c4a · Reduce startup time · epic
2. mp-8m3rt1 · Lazy-load plugins · work · lane agent2

## BLOCKED / PARKED
- mp-4d8e2b · Port the loader · parked · waiting for the API freeze · until date:2026-02-01 · resume: wk resume mp-4d8e2b

## INTEGRATION QUEUE
1. feat/mp-6c1d9a-bench · mp-6c1d9a · Startup bench · ready no · waits-on owner-word
```

- **ACTIVE**: items in state `active`, ordered by lane then `rank`, one `### lane <L> (n/limit)` heading
  per lane (`-` for an item with no lane); `limit` is from `[lanes]`. Line:
  `- <lane> · <id> · <title> · <worktree> @ <branch> · <owner> · since MM-DD HH:MM / last MM-DD HH:MM
  [· LEASE ENDED MM-DD HH:MM] · next: <first line of Resume>`. `worktree` and `branch` show `-` when
  unknown, `owner` is `unclaimed` without a claim, `last` is `active` (else `updated`), `LEASE ENDED` is
  added when `lease` is in the past, and `next` shows `(no Resume)` when there is none.
- **QUEUE**: items in state `open`, numbered from 1 in global `rank` order, at most `queue_lines`
  (default 100); more produce one line `... N more: wk ls --state open`. Line:
  `<n>. <id> · <title> · <kind>[ · lane <L>][ · blocked-by <ids>]`.
- **BLOCKED / PARKED**: items in state `parked` or `blocked` in `rank` order. Line:
  `- <id> · <title> · <state>[ · <reason>][ · blocked-by <ids>][ · until <resurface>] · resume: wk resume <id>`.
- **INTEGRATION QUEUE**: items in state `review` or `pending-merge` in `rank` order. Line:
  `<n>. <branch> · <id> · <title> · ready yes|no[ · waits-on <X>]`; `ready` is `no` when `waits-on` is
  set.
- A section with no items is an empty heading. The file ends with a newline and is rewritten only when
  its text changes.
- **Legacy.** A `WORKS.md` from phase 1 is reported by `wk fsck` as `legacy-worklist` and removed by
  `wk fsck --repair` (it is also removed the next time the worklist is rewritten).
- The `wk ls --all` listing (L0 lines, not the worklist) ends closed items with `closed <date>`.

## 11. Journal

`journal/<YYYY-MM>/<writer>.jsonl` (month of the transaction time, UTC). One JSON object per line,
sorted keys, UTF-8. All events of one transaction are appended in a single write and fsynced before
any file is changed. A torn last line is ignored on read.

| Key | Meaning |
|---|---|
| `v` | format version, `1` |
| `txn` | transaction id (a ULID); all events of one write share it |
| `ts` | UTC time of the transaction, `YYYY-MM-DDTHH:MM:SSZ` |
| `writer`, `session`, `agent` | who wrote it |
| `op` | `new`, `claim`, `takeover`, `park`, `close`, `prove`, `note`, `resume`, `mv`, `split`, `alloc`, `reassign`, `order`, `submit`, `absorb`, `lock-takeover`, `fsck` |
| `id` | item id; null for `lock-takeover` and `fsck` |
| `group` | group key the card lives in after the event (`groups/perf/startup`) |
| `from` | previous group key, only when the card moved |
| `rev` | the card's new revision |
| `title` | the card title |
| `fields` | every structured field after the event, except `hash`, as strings |
| `sections` | only the free sections that changed: `{"Summary": "..."}` |
| `when` | the full close-when list `[[checked, text, proof], ...]`, present when new or changed |
| `log` | the Log line to append |
| `why` | optional reason (close, claim takeover); `absorb` always has one |
| `ulid` | on `new`: the ULID the id was drawn from |
| `held` | on `lock-takeover`: the content of the stale lock |
| `repaired` | on `fsck`: the list of repairs made |

**Replay rule (`apply_event(card, ev)`).** Used for every live write and for `wk fsck --repair`, so
both give the same result. Start from an empty card if `card` is none, else a copy.
1. If `title` is present, set it.
2. Replace the whole field set with `ev.fields` (all values as strings).
3. For each free section in `ev.sections`, replace that section's text.
4. If `when` is present, replace the close-when list.
5. If `log` is non-empty, append it to the Log and keep the last `log_entries` lines.
6. Recompute `hash`.

Replay sorts events that have `id` and `fields` by (id, `rev`, `ts`), applies them in order, and the
last event's `group` is the card's home. Events whose card is already at `rev` or later are skipped
when finishing an interrupted write.

## 12. Lock file

`<group>.md.lock` (and `WORKLIST.md.lock`), created with `O_CREAT|O_EXCL`:

```json
{"pid": 4242, "host": "box1", "time": "2026-01-10T09:00:00Z", "writer": "box1-proj-ab12",
 "session": "pid4200", "txn": "01J...", "journal": "journal/2026-01/box1-proj-ab12.jsonl"}
```

`txn` and `journal` are added (by atomic replace) once the transaction has its events. Stale: same
host and the pid is gone, or `time` is more than 120 s old; an empty or torn file is judged by its
modification time. A stale lock is renamed aside, checked, removed, and recorded as a
`lock-takeover` event with `held`; if it carried a `txn`, the events of that transaction are applied
to the files before the new write. Waiting is capped at 10 s, then exit 4. The real clock is used,
not `WK_NOW`. Locks are taken in sorted key order.

## 13. Exit codes

| Code | Meaning |
|---|---|
| 0 | ok |
| 1 | internal error (a bug; reported loudly) |
| 2 | usage (bad arguments, name, prefix, duration) |
| 3 | not found (no store, no item, no ref) |
| 4 | conflict (lock, claim, `--if-rev`) |
| 5 | refused by a rule (missing proof, missing trigger, hand edit, budget) |
| 6 | problems found (`wk check`, `wk fsck`) |
| 130 | interrupted |

## 14. The --json envelope

Any command accepts `--json` (anywhere on the line). Success prints one object with `"ok": true`
plus the command's data (for example `id`, `rev`, `file`, `range` as `[start, end]`, `text`,
`tokens`). `wk check` and `wk fsck` print `ok: true`, a `problems` list and exit 6 when it is not
empty; each problem is `{code, id, msg, fix, group}`.

Failure prints one object and exits with the error's code:

```json
{"ok": false, "code": 5, "error": "mp-7k2qf3: parking needs a resurface trigger",
 "fix": "wk park mp-7k2qf3 --resume \"<where it stopped; the next step>\" --until date:YYYY-MM-DD | after:<id> | event:<text>"}
```

Without `--json`, the same error goes to stderr as `error: <msg>` and `  fix: <command>`. Every
refusal carries a `fix` that is the exact command to run next.

## Integration, blocking and reassignment rules (added after the first trial)

- **config:** `[git] integration_target = "main"` is the branch that queued items merge into.
- **`wk close <id> --reason done`** on an item in the integration queue (`review` / `pending-merge`) is refused (exit 5) unless a `commit:` proof is an ancestor of the integration target. The only other way is a deliberate `--unmerged --why "<why>"`, which is journalled as `"override": "unmerged"` on the close event.
- **`wk merged <id> [--commit <sha>] [--target <branch>]`** checks that the item's branch tip (or `--commit`) is merged into the target. If it is, it closes the item as done with proof `commit:<sha>`.
- **`wk queue`** computes readiness live. An item is ready when it waits on nothing, its branch has an upstream, it has no unpushed commits, and the target is an ancestor of it (it is up to date). Otherwise `why` lists the reasons: `waits on <x>`, `not pushed`, `unpushed commits`, `behind <target>`, `branch missing`. WORKLIST.md shows only `waits-on <x|nothing>`, because readiness changes with git state.
- **`wk new --blocked-by <id>...`** creates an item that is already blocked. **`wk block <id> --by <id>... [--reason]`** blocks an unclaimed item. Neither needs a Resume. A claimed item is parked instead: `wk park --blocked-by ... --resume ...`.
- **`wk reassign <id> --lane L --why <why>`** of an *active* item needs `--resume "<...>"`, or a Resume written since the claim. It records `prev-worktree: <path> @ <branch>`, and the QUEUE line shows `was in <path> @ <branch>`.
- **`orphan-worktree`:** a linked git worktree is an orphan only when no live card (active, parked, blocked or queued) names it in `worktree` or `prev-worktree`.
- **Timestamps** in WORKLIST.md carry `Z` (UTC). **Durations** (`--lease`) accept `s`, `m`, `h` and `d`.
