# Cup Racing Race Processor

Turns Assetto Corsa server result files into an additive historical dataset for
the Cup Racing league. Drop raw result JSONs into per-season folders, run one
command, and get a clean per-season dataset that the portal, the insights tool,
and future analysis consume.

No external dependencies — Python standard library only (≥3.9).

---

## Install

Pure standard library — **nothing to install**. Run it straight from the repo:

```sh
python3 -m race_processor.cli <command>     # e.g. python3 -m race_processor.cli ingest
```

On Windows, use `python` (or `py`) in place of `python3` in every command below.

Prefer the shorter `race-processor` command? Put it in a virtual environment —
this also sidesteps macOS Homebrew's `externally-managed-environment` (PEP 668)
error you get from a bare `pip install`:

```sh
python3 -m venv .venv
.venv/bin/pip install -e .
.venv/bin/race-processor ingest
```

Both forms are identical; the docs below use `race-processor` for brevity.

---

## Workflow

1. Drop AC server result JSONs into the season folder they belong to:
   `inbox/S22/`, `inbox/S23/`, …
2. Run `race-processor ingest`.

That's it. No per-venue setup, no flags to remember, no fixed race format. The
tool groups whatever sessions it finds into events (venue race-days), infers the
grids, writes `dataset/seasons/<Season>.json` + `dataset/index.json`, and (if
configured) publishes copies to your consumer repos.

Re-run any time you add more files — it only reprocesses what changed.

```
inbox/
├── S22/
│   ├── 2026_5_26_21_22_QUALIFY.json
│   ├── 2026_5_26_21_35_RACE.json
│   └── ...
├── S23/
└── ...
```

Season folders `S1`..`S24` are created automatically. Seasons can be partially
filled or empty — the tool processes whatever is present.

---

## Commands

### `race-processor ingest`  (the main command)

Scans every season folder, builds the dataset additively, publishes.

| Flag | Purpose |
|---|---|
| `--dry-run` | Report what would happen; write nothing |
| `--no-publish` | Build the dataset but don't copy to destinations |
| `--config PATH` | Use a specific `config.json` (default: current directory) |

Events whose source files and relevant config are unchanged since the last run
are skipped. Bad input never aborts the run — duplicates and aborted restarts
are dropped with a warning, unreadable files are reported, and everything valid
still processes.

### `race-processor rebuild`

Same as `ingest` but reprocesses every event from scratch and drops events whose
raw files no longer exist. Use after changing processing logic.

### `race-processor publish`

Copies the existing `dataset/` to the configured destinations without
reprocessing.

### `race-processor roster`

Lists every driver GUID and the display names it has used, for filling in
`driverNames`. Add `-o driver_roster.json` to write an editable template.

### `race-processor recap`

Once a race day is in the dataset, write one encouraging **weekend card** per
driver — every true highlight of their night, most meaningful first — as
Markdown you can paste straight into a Discord DM. Also writes a midfield
briefing for pundits. It only reads the dataset; it never states anything the
data can't back up.

```sh
race-processor recap                          # latest round of the latest season, every driver
race-processor recap --season S23             # that season's most recent round
race-processor recap --season S23 --round 2   # a specific round (venue no. 2)
race-processor recap --driver Arren           # just one driver's card
race-processor recap --season S23 --all-rounds # every round of the season, not just the latest
race-processor recap --short                  # each card cut to its top 5 lines
race-processor recap --midfield-only          # only the pundit briefing
```

Output lands in `recap/<season>/<venue>/`:

| File | What it is |
|---|---|
| `<driver>.md` | One card per driver — every true highlight as a flat bullet list, most important first (`--short`: the top 5) |
| `_everyone.md` | The round's milestones, then every battle with race and lap numbers (to find in the replay), then every card's top lines |
| `_midfield.md` | The midfield briefing — closest battles, movers, milestones |

Cards are positive by design and measured against each driver's **own history**
and their **midfield peers**, never against the race winner — so the front-runner
never sweeps every superlative. The honesty rules:

- **Passes are passes on merit.** A change of order only counts when the
  passed car was near its best pace that lap (not crashed, spun or hit) and the
  two cars never touched; a lap-1 pass only counts off a qualifying grid (other
  grids are inferred). Pass counts, signature passes, late charges and
  recoveries all use this.
- **A finish needs the flag.** A car whose last lap ended before the leader
  finished retired, wherever the result file lists it: no podium or best-result
  line. A podium needs a fourth finisher in the class, a win a second.
- **Once the round is in the official export**, finishes come from it
  (stewards' penalties included), and a dataset name missing from the official
  round is flagged.
- **Two-race nights score double** (league rule): each double-length race is
  entered twice in the official results (R1 = R2, R3 = R4). The recap maps the
  copies back onto the night's two races, so a card tells the night as raced,
  while career counts (starts, wins, podiums) include both copies, as the
  official record does.
- **A missing result file** (fewer races than the night had: the official
  round's own count once it's exported, the season's usual count before that)
  is flagged, and the night gets no sweep claim or lap total.
- Places-gained is skipped on reverse grids and untrusted grids. "Clean weekend"
  means no contact only: the result files have never logged a cut.
- **Consistency** leaves out the start lap and any lap 10%+ slower than the
  driver's best lap of that race (a spin, an off, contact). Laps are compared
  within each race and the comparisons combined across the night, so 3-lap
  races count and 2-lap races (one racing lap) drop out on their own. Quoted
  from 3 comparisons up; "Metronomic pace" at 1.5% or less.

Official standings and penalties stay in the league's own records.

**Battles** — a rival kept within a second for 3+ laps, or chased within a
second for 2+ laps and then passed cleanly — come from the lap-by-lap timing
and go on **both** drivers' cards, each told from their own side ("Kept Walnut
behind for 3 laps…" / "Chased Arren for 3 laps…"; "Passed Arren on lap 4 after
chasing…" / "Held off Josie for 2 laps…"). A card carries at most two battle
lines: multi-lap battles first, then a close finish, then a lone pass or the
closest scrap. Every battle is also listed in `_everyone.md` with lap numbers.
**Lap-1 recoveries** (lost 2+ places on lap 1 off a qualifying grid, won 3+
back by passing) come from the same timing.

**Career milestones** — debut, first win / podium / top 5 / top 10, career-best
finish, best result in seasons, 25th/50th/100th start, Nth win and podium, Nth
season, welcome back after a season away, race nights in a row, first time
finishing ahead of a long-time rival, first pole / fastest lap, and the season
head-to-head with the nearest rival in the season order ("Ahead of Allan in 9 of
16 races together this season" — only when leading, or level with a driver
with the stronger record). These come from
the league's **official results export** (`insightsDir`, the
`cup-racing-insights` repo), never from the race files, which are missing races
in every past season. Run the data deploy before the recap so the export is
current; the recap prints a `Note:` when it isn't:

- The round you're recapping is usually not exported yet. Its milestones then use
  on-track results — check them against any penalties before sending.
- An earlier round missing from the export is filled from on-track results, and
  named in the note.
- A driver not in `driverNames` gets no career facts (their history can't be
  matched) — run `race-processor roster`.
- No `cup-racing-insights` folder (e.g. on the Windows host): milestones are
  skipped, everything else works.

---

## Configuration — `config.json`

Auto-created with defaults on first run. Keys:

| Key | Default | Purpose |
|---|---|---|
| `inboxDir` | `"inbox"` | Drop-zone root (season subfolders live here) |
| `datasetDir` | `"dataset"` | Where the output dataset is written |
| `publishDestinations` | `[]` | Folders to mirror the dataset into (consumer repos) |
| `driverNames` | `{}` | Map Steam **GUID** → canonical league name (preferred) |
| `driverAliases` | `{}` | Map display **name** → canonical name (fallback, no GUID) |
| `trackDisplayNames` | `{}` | Map `TrackName\|TrackConfig` → a nice venue name |
| `eventGapHours` | `4` | Sessions more than this far apart start a new event |
| `restartWindowMinutes` | `30` | Window for detecting aborted-restart duplicates |
| `insightsDir` | `"../cup-racing-insights"` | Repo holding the official results export, for recap career milestones |

Relative paths resolve against the config file's directory. Editing
`driverNames`, `driverAliases`, or `trackDisplayNames` automatically reprocesses
affected events on the next `ingest`.

> **`config.json` allows comments.** Whole-line `//` or `#` comments are stripped
> before parsing, so the file documents itself — its header block lists what to
> change each season.

### Setting up a new season

Most seasons need nothing. When one does, edit `config.json`:

| If the season… | Edit… |
|---|---|
| runs a reverse grid | `reverseGridSeasons` — add the season ID, e.g. `"S24a"` |
| is multi-class | `seasonClasses` — copy the `S24a` block (a champion **per class**) or the `S18a` block (one **combined** champion) and adjust the car-model patterns |
| has new drivers | `driverNames` — run `race-processor roster` to list unmapped GUIDs, then paste `guid → name` pairs |
| shows an ugly auto venue name | `trackDisplayNames` — map `"<track>\|<config>"` to a clean name |

Editing any of these reprocesses the affected events on the next `ingest`.

### Mapping drivers to your league names

A driver is identified by their Steam **GUID**, so one person stays one driver
even if they change their Steam display name or cycle through car slots in a
session. Map GUIDs to your canonical names with `driverNames`:

```json
"driverNames": { "76561198056789142": "Josie" }
```

To get the full list of GUIDs to map, run:

```sh
race-processor roster -o driver_roster.json
```

That writes every driver GUID with the display name(s) it has used and the
seasons it appears in. Fill in the canonical name for each, then copy the
`guid → name` pairs into `driverNames` and re-run `ingest`. (`driverAliases` is
only needed for the rare entry that has no GUID.)

Example:

```json
{
  "inboxDir": "inbox",
  "datasetDir": "dataset",
  "publishDestinations": [
    "../cup-racing-test-portal/sim-racing-historical-viz/data/cup-dataset",
    "../cup-racing-insights/data/cup-dataset"
  ],
  "driverAliases": { "toby_racing94": "Toby" },
  "trackDisplayNames": { "csp/2144/../jr_road_atlanta_2022|full": "Road Atlanta" },
  "eventGapHours": 4,
  "restartWindowMinutes": 30
}
```

---

## Output

An additive dataset under `dataset/`:

```
dataset/
├── index.json          # registry of seasons, events, drivers, data-quality notes
├── SCHEMA.md           # the full field-by-field contract for consumers
└── seasons/
    └── S22.json        # one file per season
```

See **[dataset/SCHEMA.md](dataset/SCHEMA.md)** for the complete schema. In short,
each race records per driver: lap & sector times, cuts, tyres, lap-by-lap
positions, positions gained/lost, derived overtakes, qualifying-vs-race deltas,
pace, the finishing result, and car contacts — plus grid inference metadata and
full provenance (which files fed each event, what was dropped and why).

Drivers are tracked by Steam ID + car, so two people sharing a display name stay
separate (`Alex` and `Alex (car 2)`).

---

## How grids are inferred

AC result files don't store the grid. A qualifying session immediately before a
race is trusted as that race's grid (the league convention). For a race that
follows another race, the previous finish and its reverse are compared against
the race's lap-1 order to decide standard vs reverse grid. Every race records
`gridSource`, `gridConfidence`, and `gridScore` so the decision is auditable;
when confidence is low, position-change stats are left `null` rather than
computed from a guessed grid.

---

## Duplicates and restarts

Handled automatically — no manual file deletion:

- **Byte-identical files** → the earliest is kept, the rest dropped.
- **Aborted restarts** (a short session right before a full one on the same
  track) → the aborted one is dropped; a race whose leader completed the
  distance is never dropped.

Every decision is logged to the console and recorded in the event's provenance.

---

## Tests

```sh
pip install pytest
pytest -q
```
