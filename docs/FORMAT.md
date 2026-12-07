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

- **config:** `[git] integration_target = "main"` is the branch that queued items merge into. Since 0.4.1 the check
  compares with `<remote>/<target>` after a bounded `git fetch` (optional `[git] remote` (default `origin`) and
  `fetch_timeout` seconds (default 15)); offline it falls back to the local branch and the last known remote ref
  with one warning. A repository without a remote uses the local branch.
- **`wk close <id> --reason done`** on an item in the integration queue (`review` / `pending-merge`) is refused (exit 5) unless a `commit:` proof is an ancestor of the integration target. The only other way is a deliberate `--unmerged --why "<why>"`, which is journalled as `"override": "unmerged"` on the close event.
- **`wk merged <id> [--commit <sha>] [--target <branch>]`** checks that the item's branch tip (or `--commit`) is merged into the target. If it is, it closes the item as done with proof `commit:<sha>`.
- **`wk queue`** computes readiness live. An item is ready when it waits on nothing, its branch has an upstream, it has no unpushed commits, and the target is an ancestor of it (it is up to date). Otherwise `why` lists the reasons: `waits on <x>`, `not pushed`, `unpushed commits`, `behind <target>`, `branch missing`. WORKLIST.md shows only `waits-on <x|nothing>`, because readiness changes with git state.
- **`wk new --blocked-by <id>...`** creates an item that is already blocked. **`wk block <id> --by <id>... [--reason]`** blocks an unclaimed item. Neither needs a Resume. A claimed item is parked instead: `wk park --blocked-by ... --resume ...`.
- **`wk reassign <id> --lane L --why <why>`** of an *active* item needs `--resume "<...>"`, or a Resume written since the claim. It records `prev-worktree: <path> @ <branch>`, and the QUEUE line shows `was in <path> @ <branch>`.
- **`orphan-worktree`:** a linked git worktree is an orphan only when no live card (active, parked, blocked or queued) names it in `worktree` or `prev-worktree`.
- **Timestamps** in WORKLIST.md carry `Z` (UTC). **Durations** (`--lease`) accept `s`, `m`, `h` and `d`.

## 15. Format 2 (pool, research, scoring, archive)

Format 2 is a superset of format 1: every format-1 card is a valid format-2 card. Markers:
`config.toml [project] format = 2`, journal events `"v": 2`, `.idx` header `wk-idx 2` (an `.idx` of
another version is ignored and rebuilt). A store whose config has no `format` line is format 1: `wk`
reads it but refuses to write (exit 5, fix `wk fsck --repair`). `wk fsck` reports `format-old`;
`wk fsck --repair` migrates: it inserts `format = 2` under `[project]`, appends the tables
`[sections]`, `[scoring]`, `[portfolio]` when missing, changes no existing line, and rebuilds every
`.idx`. A store with a format newer than the program is refused (exit 5, fix `upgrade wk`).

### 15.1 States

Live states are now `open`, `active`, `review`, `pending-merge`, `parked`, `blocked`, `regressed`,
`option`, `shelved`. Closed states are unchanged.

- `option`: in the pool, upstream of the commitment point. Never in WORKLIST.md, never claimable
  (`wk claim` refuses, exit 5, fix `wk commit <id>`), not counted in any WIP or queue.
- `shelved`: an option set aside with a resurface trigger. Never in WORKLIST.md. Keeps every section.
- `regressed`: a done item whose proof was reverted (wave 2 sets it). Shown in the WORKLIST QUEUE
  with `· REGRESSED`; claimable like `open`.

Transitions (every one is a journalled event; `--why` is stored as the event's `why` and in the
log line):

| Command | From | To | Needs |
|---|---|---|---|
| `wk new --option ...` / `wk idea "<title>" [--abstract T]` | - | `option` | `wk idea` = `wk new --option --kind idea` |
| `wk commit <id> [--lane L] [--why T]` | `option`, `shelved` | `open` | gets a fresh bottom-of-queue rank unless it has one |
| `wk park <id> --until <trigger> --caveats T` on an option | `option` | `shelved` | a trigger; `--caveats` unless the card's Caveats section is non-empty; no Resume needed |
| `wk reopen <id> --why T` | `shelved` | `option` | |
| `wk reopen <id> --why T` | closed | `open` (or `option` if it was closed from the pool) | restores the full card from the archive |
| `wk close <id> --reason dropped --why T` | any live | `dropped` | shrinks like any close (15.6) |

### 15.2 New structured keys and the layout

| Line | Keys |
|---|---|
| 1 | `state`, `kind`, `class`, `mode`, `rank`, `rev`, `hash` |
| 2 | `parent`, `blocked-by` |
| 3 | `lane`, `claim`, `since`, `active`, `lease` |
| 4 | `worktree`, `branch`, `prev-worktree` |
| 5 | `resurface`, `reason`, `waits-on`, `parked` |
| 6 | `verdict`, `confidence`, `evidence`, `review-due` |
| 7 | `value`, `odds`, `cost`, `info` |
| 8 | `closed`, `by`, `proof`, `proof-checked`, `archived` |
| 9 | `learned` |
| 10 | `source`, `aliases` |
| 11 | `created`, `updated`, `resumed` |

- `mode`: `explore` or `exploit` (W1-5).
- `parked`: UTC time of the last park or shelve (used by `area:` triggers; for cards without it,
  `updated` stands in).
- `verdict`: `open|supported|refuted|inconclusive` (kind `hypothesis` only). `confidence`: integer
  0-100, the belief that the claim holds, set only together with a verdict.
- `evidence`: comma-separated `+<finding-id>` (for) and `-<finding-id>` (against), in order of
  recording, no duplicates of the same sign and id.
- `review-due`: comma-separated `<cause> <id>` pairs, causes `evidence` (evidence was recorded on a
  hypothesis this item depends on), `verdict` (that hypothesis's verdict changed) and `area` (a
  finding in a watched area). Example `review-due: evidence mp-4d8e2b, verdict mp-77aa01`.
- `value`, `odds`, `cost`, `info`: integers 1-5, all optional. `odds` is the chance the item works
  (the ICE/RICE "confidence"; it is named `odds` so it never clashes with the verdict `confidence`).
- `proof-checked`: UTC time of the last proof re-check (wave 2). `archived`: the archive file path
  of a shrunk closed card, relative to the store (`archive/2026/groups/perf/startup.md`).
- `source`: `<file basename>#<row id>` of an import (W1-8). `aliases`: comma-separated former ids
  (wave 2 sync).

### 15.3 Kind sections

Besides `Summary`, `Close when`, `Resume`, `Log`, `Links`, a card may have the sections that
`[sections]` lists for its kind (`"*"` for every other kind). Defaults:

| Kind | Sections |
|---|---|
| `idea` | `Abstract`, `Value`, `Open questions`, `Caveats` |
| `hypothesis` | `Claim`, `Prediction`, `Kill criterion`, `Caveats`, `Evidence` |
| `experiment` | `Method`, `Result` |
| `finding` | `Result`, `Caveats`, `Implications` |
| `question`, others | `Caveats` |

Kind sections are rendered after `Links`, in the order they were first written; hand-added unknown
sections are kept as before. All of them are free text: a hand edit is absorbed (the `.idx`
`sechash` column is now `Name=<6 hex>` pairs joined by `|`, for every free-text section). Budget:
`[budgets] section_lines` (12) per section, refused on write; `Evidence` instead keeps its last
`evidence_entries` (20) lines, older ones stay in the journal. An event's `sections` map may name any
section; an empty text removes a non-standard section. An event with `"reset": true` replaces all
sections and close-when lines with the ones it carries (shrink and restore).

`wk note <id> --section <Name> "<text>"` appends a line to that section (`--replace` replaces it).
A section not allowed for the kind is refused (exit 5; the fix lists the allowed ones).

Profiles: `wk init --profile software|research|both` (default `both`) writes `[kinds] items`:
software `work bug finding epic goal chore`; research `goal idea question hypothesis experiment
finding chore`; both the union. A kind in both `items` and `registers` (`question`) is an item;
`wk new -k question --register` makes a register entry. A migrated store keeps its kinds: add
`idea`, `hypothesis`, `experiment` (and `question` if wanted) to `[kinds] items` by hand.

### 15.4 Verdicts, evidence, re-review

- `wk verdict <hyp> <open|supported|refuted|inconclusive> --confidence N --why T` sets `verdict`
  and `confidence` and appends to `Evidence`: `- <YYYY-MM-DD HH:MM> verdict <v> <N>: <why>`.
  The journal event is op `verdict` with `why`. A refuted or inconclusive hypothesis stays live.
- `wk evidence <hyp> --for|--against <finding-id> --why T` adds `+id`/`-id` to `evidence` and
  appends `- <YYYY-MM-DD HH:MM> +<id>: <why>` (or `-<id>`). The finding must exist and be of kind
  `finding`.
- Both commands add `review-due` (`evidence <finding-id>` or `verdict <hyp-id>`) to every LIVE item
  whose `parent`, `blocked-by` (or `depends-on`, an alias accepted on input only) names the
  hypothesis, in the same transaction (journalled op `review-due` per item, `why` names the cause).
  Duplicate pairs are not added twice.
- `wk reviewed <id> --why T [--cause "<cause> <id>"]` clears one pair, or all without `--cause`.
- `wk now` shows a section "Re-review" (json key `rereview`) with every live item that has
  `review-due`.

### 15.5 Triggers (added)

| Trigger | Valid when | Due when |
|---|---|---|
| `area:<area>` | non-empty | a `finding` whose group's first path segment (or register area) is `<area>` was created or closed after the card's `parked` time |

### 15.6 Shrink and archive on close

Every close (`wk close`, `wk merged`) of an item writes, in the same transaction, the full card as
it stood just before the close (with the close fields added) to `archive/<YYYY>/<group key>.md`
(year of the close; same group-file format, one card per id, a later archive of the same id
replaces the earlier one) and shrinks the card in its group file to:

- keys: `state`, `kind`, `parent`, `closed`, `by`, `proof`, `learned`, `verdict`, `confidence`,
  `evidence`, `source`, `archived`, `created`, `updated`, `rev`, `hash`;
- sections: `Caveats` and `Abstract` when non-empty, nothing else.

The close event carries `"reset": true` with the shrunk sections and `"archive": {"title", "fields",
"sections", "criteria"}`, the full pre-shrink snapshot (`criteria` = the Close when list; the archived
card's `was` field holds the pre-close state), so a journal replay rebuilds both files. Archive files
keep the group key (`archive/2026/groups/core/cli.md`) and list cards sorted by id.
Archive files are written under the group's lock. `wk show <id>` shows the shrunk card; `wk show
<id> --full` shows the archived one. `wk reopen <id> --why T` restores the archived snapshot (event
`reset: true`, op `reopen`), sets state `open` (or `option` when the pre-close state was `option` or
`shelved`), clears `closed`, `archived` and `proof-checked`, and removes the id from the archive file.
Live cards (including `parked`, `option`, `shelved`) never shrink. Closed format-1 cards are not
shrunk retroactively.

### 15.7 Scoring and ordering

- `wk score <id> [--value N] [--odds N] [--cost N] [--info N] [--mode explore|exploit] --why T`
  (op `score`).
- `[scoring] formula`: `ice` = `value * odds * (6 - cost)`; `rice` = `value * odds * info / cost`;
  `wsjf` = `(value + info) / cost`; or an expression over `value odds cost info` with `+ - * / ( )`,
  numbers and `min max` (evaluated on a whitelisted AST; anything else is refused). A missing field
  counts as 3. A card with none of the four has no score.
- `wk rerank --suggest [--pool|--queue]` (default `--queue`) prints the moves that would sort the
  scored items by score, highest first, each as `<id> <old position> -> <new position> (score S,
  delta D)`; it changes nothing. `wk rerank --apply <ids...|all> --why T` applies them (op `order`,
  one event per moved card, all with the same `why`). Unscored items keep their places.
- `wk order` now requires `--why` (exit 2 without it).
- `wk changes --since <YYYY-MM-DD|duration> [--id X]` lists, from the journal, every event that
  changed `state`, `rank`, `verdict`, `confidence`, `lane`, `claim` or `review-due`, as
  `<ts> <id> <op> <field>: <old> -> <new> · why: <why or "-">`.

### 15.8 Portfolio

`wk portfolio` counts `active` + `open` items by `mode` (no mode = `unset`) against
`[portfolio] explore_share`, e.g. `explore 2/10 (20%, target 20%)`. `wk now` gains a section
"Resurface (untouched options)" (json key `resurface_options`): options with `info >= 4` whose
`updated` is older than `resurface_days`.

### 15.9 Views

- `wk pool [--area A] [--kind K] [--all]`: options by score (then rank), one line each:
  `<id> · <title> · <kind> · score S · <mode> · <verdict>`; `--all` adds shelved ones with their
  trigger.
- `wk tree <id> [--depth N]`: the item and its descendants by `parent`, indented two spaces per
  level, each line `<id> [<state>] <title> · <kind>` plus `· <verdict> <confidence>` for hypotheses;
  at most `tree_lines` lines, then `… N more`.
- `wk research [--area A]`: live and closed hypotheses: `<id> · <title> · <verdict> <confidence> ·
  trend <c1>→<c2>→… · evidence +F/-A`, the trend from the journal's verdict events (last 5).

### 15.10 Import

`wk import <file.md|file.csv> --map "col=field,..." [--state option|open] [--group G] [--kind K]
[--dry-run]`. CSV: the header row names the columns; Markdown: a pipe table (first table in the
file). Mappable fields: `title` (required), `summary`, `kind`, `parent`, `value`, `odds`, `cost`,
`info`, `mode`, `class`, `id` (the row id for `source`; default the 1-based row number) and
`section:<Name>`. Each created card gets `source: <basename>#<row id>`; a row whose `source` already
exists in the store is skipped (reported `skip`), so a re-run creates no duplicates. `--dry-run`
prints `new|skip <source> <title>` and writes nothing. Default state `option`.

### 15.11 The journal `why`

Any event may carry `"why": "<text>"`. Commands that change state, priority, owner, verdict or
review status record it there and in the log line. `wk changes` reads it.

### 15.12 Lane lock

Claims (and every command that moves an item into `active` or changes its `lane` while active)
take the store-wide lock `lanes.lock` before the group lock and recount the lane's WIP from fresh
rows while holding it, so two claims on different groups cannot both take the last slot.

### 15.13 Evidence registry (records of measurements and evidence)

A **record** logs one measurement or piece of evidence once, with what is needed to understand or
reproduce it, linked to any number of targets.

- Files: `evidence/<area>/<YYYY-MM>.md` (month of creation; area from `--area`, default `general`),
  group key `evidence/<area>/<YYYY-MM>`, same card format, sentinel and `.idx` as group files, scanned
  by `group_keys()` with `groups/` and `registers/`.
- Id: `ev-` + the usual ULID tail (the store prefix is not used).
- `state: record`, `kind: evidence`. A record is never live and never closed: it is not in
  WORKLIST.md, `wk now`, the queue, the pool or WIP, and `claim`, `park`, `close`, `commit`, `order`
  refuse it (exit 5).
- APPEND-ONLY: after creation no structured key changes, except that `wk note` may append to the free
  sections. A correction is a new record with `supersedes: ev-…`; the old one is listed as
  superseded by the reverse lookup (never edited).

Keys (layout lines after `verdict ...`):

| Key | Meaning |
|---|---|
| `etype` | `measurement`, `test-run`, `benchmark`, `observation`, `log`, `review` |
| `targets` | comma-separated item ids, `group:<group key short form>` and/or `project` |
| `series`, `baseline`, `supersedes` | series name; `ev-` id of the baseline record; `ev-` id corrected |
| `metrics` | `key=value[unit]` pairs joined by one space, e.g. `p50=53us p99=0.61ms loss=0/4492` |
| `criterion` | free text, e.g. `p99 < 1ms` |
| `verdict` | on records: `pass`, `fail` or `info` |
| `conditions` | `key=value` pairs joined by `; ` (values never contain `;`), auto-captured first, then the user's |
| `method` | the exact command (one line) |
| `script` | `<path>@sha256:<16 hex>` of the script run, when given |
| `artifact` | `<path or URL> sha256:<16 hex> size:<bytes>` entries joined by `; ` (a URL has no hash) |

Title = the `what` (quantity or claim). Sections: `Result` (human-readable values), `Caveats`,
`Notes` (appended by `wk note`).

Auto-captured conditions (by `wk measure`): `commit` (code HEAD sha, 12 hex), `dirty` (`yes|no`),
`branch`, `host`, `os` (system + release), `python`, `wk` (version), `date` (UTC), `by`
(agent@writer); a missing one (no git) is left out, never guessed.

Commands:

- `wk measure "<what>" --targets T [T...] [--type measurement] [--area A] [--metric k=v]...
  [--cond k=v]... [--cmd "<command>"] [--script <path>] [--artifact <path|url>]... [--criterion T]
  [--verdict pass|fail|info] [--result T] [--caveat T] [--series S] [--baseline ev-…]
  [--supersedes ev-…]` creates a record (op `measure`). Each target must exist (`project` and
  `group:<g>` are always valid when the group exists). `--metric` keys: see 15.17.
- `wk evidence ls [--target X] [--series S] [--since D] [--project]`: L0 lines
  `<id> · <what> · <etype> · <verdict or -> · <metrics>` newest first.
- `wk evidence show ev-…`: the record (alias of `wk show`).
- `wk evidence compare ev-a ev-b`: per metric `key: a -> b (delta, %)` (numbers with the same unit;
  otherwise `not comparable`), then every condition that differs `key: a | b`, then a line
  `comparable: yes|no` (no when any condition other than `date`, `by`, `commit`, `dirty` differs, or
  units differ).
- `wk evidence <hyp> --for|--against <id>` (15.4) also accepts an `ev-` record as the evidence.
- `wk show <item>` and `wk show group:<g>` end with the records that target them, as L0 lines
  (at most 10, then `… N more: wk evidence ls --target X`).
- Proofs: `--proof evidence:<ev-id>` is stored as `evidence:<ev-id>`; it counts as verified only
  when the record exists and its verdict is `pass`, otherwise the close/prove is refused (exit 5)
  unless given as `unverified:`. `bench:<id>` resolves the same way when `<id>` is an `ev-` id
  (stays recorded-only otherwise, as in format 1).
- `wk check` problems: `evidence-no-conditions`, `evidence-no-method` (no `method` and no `script`),
  `evidence-artifact-missing` (a local path that does not exist), `evidence-artifact-changed`
  (sha256 differs), `evidence-script-changed`.
- `wk import ... --kind evidence` maps table rows to records (`what`, `etype`, `targets`, `metrics`,
  `conditions`, `method`, `verdict`, `result`, `series`, `date`); auto-capture is off for imports
  (conditions come from the table only), `source:` keeps it idempotent.

### 15.14 Links, anchors and the store map (format part of W1-11)

Typed links on a card (one structured line each; the line layout gains `refs` and `related` after
`source`, `aliases`):

- Existing: `parent`, `blocked-by`, `by` (supersedes/duplicate), `evidence`; records' `targets`.
- `refs:` external files with a stable anchor, as STANDARD Markdown relative links (paths relative to
  the code repository root), each followed by ` h=<8 hex>` (SHA-256 of the anchored span's text,
  lines joined by `\n`), entries joined by `; `:
  `refs: [ADR 25](docs/adr/0025.md#L120-L180) h=1a2b3c4d; [design](docs/DESIGN.md#lane-lock) h=9f8e7d6c`.
  Anchors: `#L<a>-L<b>` (a line range, GitHub/VS Code style), `#L<a>` (one line), `#<heading-slug>`
  (GitHub slug: lower case, spaces to `-`, punctuation removed; the span is the heading's section up
  to the next heading of the same or higher level), or no anchor (the whole file; `h` over the file).
  The label is free text without `]`. Plain-text output prints a ref as `path:<a>` (or `path`).
- `related:` comma-separated `<id or group:<g>>[ (<role>)]`, roles `implements`, `tests`,
  `documents`, `caused-by`, or free text without `,` and `)`:
  `related: mp-4d8e2b (implements), group:core/cli (documents)`.
- Computed, never stored: links into code from `Work: <id>` trailers and the branch diffstat.
- Backlinks (target -> sources) live in the gitignored `.index/` folder, rebuilt from the cards by
  `wk fsck` (and lazily when stale); the format of `.index/` is a local cache, not part of the store
  format.
- Anchor durability: `wk check` re-resolves each ref. A line range whose hash no longer matches is
  searched for by content (the same lines elsewhere in the file: relocate), then by heading; `wk fsck
  --repair` writes the relocated anchor (journalled op `ref-relocate` with the old and new anchor).
  Not found, or a deleted file: problem `ref-broken` with a fix line.

Generated files (derived, regenerated on every write like WORKLIST.md; never edited by hand):

- WORKLIST.md and the views print each id as a Markdown link to its card's exact lines:
  `[mp-7k2qf3](groups/perf/startup.md#L40-L58)` (paths relative to the store root). Structured lines
  of cards keep plain ids (the card format is unchanged).
- `INDEX.md` (llms.txt style), the single entry point when an agent has no item: a `# <project>`
  line, a one-line blockquote of how to use it, then `## Areas` (one line per group:
  `- [<group>](groups/<group>.md): <live> live, <active> active, <open> open; top: <id links>`),
  `## Registers` (one line per register file with counts), `## Evidence` (one line per series:
  latest record link, verdict, headline metrics), `## Pool` (option count, top 5 by score). Bounded
  by `[budgets] index_lines` (default 150); overflow ends with `… more: wk ls`.

### 15.15 Stores outside the code repository, and mirrors (config.toml, optional keys)

Both keys are optional; a store without them behaves as before.

- `[project] code_root = "<absolute path>"`: the code repository whose refs, branches and `refs` paths wk
  resolves. Written by `wk init --store <dir>`. Absent: derived from the working directory (git top level).
  A store created with `--store` lives in `<dir>` itself (no `.works` folder), has `[git] autocommit = false`
  (with `--git`: `<dir>` is its own repository with autocommit), and nothing is written into the code
  repository. Find it with `WK_STORE=<dir>` (shell or agent environment).
- `[mirror]`: `"<path, relative to the code root or absolute>" = "<view command line>"`. After every write
  wk regenerates each file from the view's text output. Allowed views (read-only whitelist): `list`, `pool`,
  `research`, `now`, `tree`, `context`, `evidence ls`. First line of a file:
  `<!-- wk-mirror sha=<16 hex of the body> view="..." ... -->`. A file whose body no longer matches that
  hash (or a file without the header) is never overwritten: `wk check` reports `mirror-edited`
  (`wk mirror --show <path>`, then `wk mirror --force <path>`). A missing file is created.
  `wk mirror` regenerates all; `--add <path> "<view>"` and `--remove <path>` edit `config.toml` in place
  (comments kept). Mirrors never commit anything.

### 15.16 Claims without a worktree, claims for another worktree, release, agent names

Optional `config.toml` keys (a store without them behaves as before):

```toml
[claims]
bind_worktree = true        # false: claims bind to no git worktree (shared checkouts, remote machines)
unbound_kinds = ["idea", "hypothesis", "experiment", "question"]   # these kinds never bind (default: none)
```

- An unbound claim (`bind_worktree = false`, a kind in `unbound_kinds`, or `wk claim <id> --no-worktree`)
  sets no `worktree`/`branch`; an earlier binding moves to `prev-worktree`. Where it was claimed
  (`host:cwd`) is written in the claim's log line only. `--no-worktree` against a bound default needs
  `--why` (in the event). The one-item-per-worktree rule and `worktree-missing` skip unbound items.
  The WIP limit of the lane still applies.
- `wk claim <id> --worktree <path>` binds the claim to the git worktree at `path` (a coordinator
  claiming for an agent in another linked worktree). When the cwd's worktree is busy and the item
  already has its own existing worktree, the fix line names it (`cd <it> && wk claim <id>`, or
  `--worktree <it>`) instead of proposing a new worktree.
- `wk release <id> --why T` (op `release`, event `why`, `from` = the old claim) removes `claim`,
  `since`, `lease`, `active`, `worktree`, `branch` (the binding moves to `prev-worktree`); `active`
  becomes `open`; `lane` and the Resume stay. Another agent's running lease needs `--force`.
- Agent names: `--as`, else `WK_AGENT`, else the OS user. `wk --agent <name> <command>` sets
  `WK_AGENT` for one call. A claim by `<os user>@<writer>` re-claimed by `<name>@<same writer>` is a
  role change, not a takeover: no flag, `since` kept, log `role change: <old> -> <new>`, event
  `role-from`. Between two named agents it stays a takeover. A WIP refusal of the default identity
  (no `--as`, `--lane`, `WK_AGENT`, `WK_LANE`) says how to name a subagent.
- Hook `pre-tool` (`wk hooks install --claude --agent-ids`, PreToolUse on Bash): inside a subagent
  (hook input `agent_id`, `agent_type`), a plain `wk ...` call (no shell operators, substitutions or
  redirections, and no `--agent`/`--as`/`WK_AGENT` yet) becomes `wk --agent <agent_type>-<first 8 of
  agent_id> ...` and is allowed (`permissionDecision: allow`; deny and ask rules still apply).
- The Stop hook runs `wk check` without the git proof check and ignores info-level problems.
- The proof check caches `git patch-id` results per code repository in `<git common dir>/worktrack-patch-ids.json`
  (keyed by the integration target's head; later runs scan only the commits added since). It is local, never in the store.
- `WK_TIMING=1`: every call prints `wk timing: <total>; git ..; fsync ..; lock ..` on stderr (diagnostics only),
  and, since 0.4.1, `wk timing git calls: <argv[0..2]> <ms> ms; ...` (slowest first).

### 15.17 Remote artifacts, metric keys, external refs

Additions to 15.13 and 15.14. All are optional markers: an older wk reads such stores unchanged.

- `wk measure --artifact-remote host:path[#sha256=<16-64 hex>]` (repeatable) records a file that lives
  on another machine. wk never reads it. It is stored in the `artifact` line as an entry
  `remote://host:path unverified` (no hash given) or `remote://host:path claimed-sha256:<hex>` (the
  hash is the claim of the writer, never checked locally). The `remote://` scheme makes an older wk
  treat the entry as a URL (skipped). `path` holds no whitespace, `;` or `#`. `wk evidence ls` appends
  `· unverified artifact` to such a record; `wk check` reports `artifact-unverified` at level `info`.
  Local `--artifact` is unchanged.
- Metric keys (`--metric key=value[unit]`) use exactly `A-Z a-z 0-9 _ . - /` (case kept, `/` allowed
  for names like `val/loss`). Any other character is refused (exit 2) with the key, the allowed
  charset and a fix line. A key never contains `=`, so the stored `metrics` line (pairs joined by one
  space, key up to the first `=`) parses back unchanged. Replaces the `[a-z0-9_.-]+` of 15.13.
- Problem levels: a problem may carry `"level": "info"` (JSON). It is listed by `wk check` but does
  not make the exit code 6 (only problems without that level do).
- `wk link --ref` accepts an absolute path or a path outside the code root (a sibling repository).
  It is stored as written and followed by ` ext` after the hash:
  `[notes](/srv/other/notes.md#L2-L9) h=1a2b3c4d ext` (an older wk ignores the marker and sees
  the file as missing). An absolute path inside the code root is stored relative, without the marker;
  paths inside the root behave exactly as in 15.14. The file must be reachable when linking (the hash
  is made then). `wk check` resolves an external ref like any other (`ref-moved`, `ref-broken`,
  `ref-missing-file` where the file exists); when the file is not reachable it reports
  `ref-unreachable` at level `info`.

### 15.18 Import field help, group fork guard

**Import field help.** `wk import --help` lists the allowed `--map` fields and sections. `wk import
--show-map-fields [--kind K]` prints them per kind (all kinds without `--kind`; `--json` gives
`{kind: {fields, sections}}`) and exits 0. Every import error about an unknown field or a misplaced
section names the column, the kind and the allowed list, with a fix line. Field names, `section:<Name>`
names and column names in `--map` are matched ignoring case and surrounding space, and are mapped to the
canonical spelling.

**Group fork guard.** A command that would create a group by name (`wk new -g`, `wk mv`, `wk split`,
`wk import -g`) is refused (REFUSED) when the group does not exist yet and either (a) `groups/<key>/`
already holds groups (a flat `k3.md` would fork `k3/deliver.md`, `k3/predict.md`), or (b) a sibling of the
same name in a near form exists (case, `-`, `_`, `.` ignored: `k-3` for `k3`). The fix line names the
existing groups and `--new-group`, which allows the creation. Nesting a new child under an existing flat
group (`k3/x` while `k3.md` exists) is normal and allowed; existing groups are never refused. One helper,
`Store.check_new_group(key, allow_new)`.

### 15.19 Autopush, several blockers

- **Autopush.** Optional `[git] autopush = false` (default false; a store without the key behaves as
  before). When true and an autocommit made a commit, the store branch is pushed to its upstream (or
  `origin <branch>` when no upstream is set). The push has a 20 s timeout and up to 3 tries with a small
  backoff. Since 0.4.1 the push is ASYNC: the write only marks a push as wanted and starts a detached
  worker (`wk _autopush <store>`); one worker runs per store (flock in the system temp dir), and writes
  that land during a push cause one more push (coalesced). The write path makes no push call and
  never waits. A failure is recorded (temp dir) and shown by `wk check` as `unpushed` with the last
  error. A store without any remote skips the push silently. With autopush off no extra process starts.
  `wk check` reports `unpushed` when the store branch is ahead of `origin/<branch>` (or its upstream),
  or was never pushed, or the last background push failed (local refs only; no network).
- **Readiness (0.4.1).** `wk queue` compares a branch with `<remote>/<branch>`; an upstream that is another
  branch (a worktree branch cut from `origin/main`) is ignored. "not pushed" only when that ref is missing.
- **Auto-unblock (0.4.1).** The write that closes the last blocker of a `[blocked]` item (and `wk now`,
  `wk fsck --repair` for stores written earlier) sets it to `open`, keeping lane, rank and Resume, journalled
  as op `unblock`. `wk fsck` reports `blockers-closed` for an item stuck that way.
- **Several blockers.** `blocked-by: a,b,c` is shown in `wk ls` and in WORKLIST (QUEUE, BLOCKED / PARKED)
  as `blocked-by a,b,c (2 live)` (the count of blockers not yet closed). A stored `resurface: after:<first>`
  stays for compatibility, but an `after:` trigger of an item with `blocked-by` is due only when every
  blocker is closed (a missing id counts as not closed).
