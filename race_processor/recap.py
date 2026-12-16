"""Post-round recap: per-driver encouraging weekend cards from the dataset.

Reads the additive dataset the processor already writes (no extra data, no
external deps) and, for one venue weekend, lists every *true*, positive thing
each driver did, most meaningful first. Output is clipped, factual Markdown,
ready to paste into a Discord DM.

Design rules (see the league's recap notes):

- **Positive-only by construction.** We only ever create an anecdote for a good
  fact. There is no code path that says "you lost places" or "you were slowest".
- **Self- or cohort-relative, never field-relative.** A driver is measured
  against their own history or their midfield peers, never against the alien at
  the front — otherwise the dominant driver sweeps every superlative and the
  midfield feels worse. Field-wide "crowns" are cohort-scoped (the pack, i.e.
  drivers who finished outside the podium) and so never land on the runaway
  leader.
- **Ranked, flat bullets.** Facts are selected and ordered by impact — the
  highest-impact fact first, then two facts from *different* categories, then
  everything else — but rendered as one plain bullet list, with no headline
  emphasis or "More" section. `short=True` keeps only the top few lines.
- **Honest.** Every line traces to a dataset field. Places-gained is skipped when
  the grid could not be trusted (`positionChanges is null`). Consistency skips
  the start lap and incident laps. `contacts` counts collisions, not fault, so a high
  count is never framed as a negative — only a clean sheet is mentioned. A car
  that completed under 75% of its class leader's laps is treated as retired: no
  win, podium or season-best line. Late-race charges and lap-1 recoveries count
  real passes only, never places handed over by a car ahead retiring.
- **Class-aware only where the league is.** On a split-title season (S14, S24a)
  finishes, battles and crowns are within class, like the official results; on
  a combined season (S18a/b) they're overall.
- **Battles go on both drivers' cards**, each told positively from that side
  (kept behind / passed after a chase; chased / held off). At most two battle
  lines per card, real battles and photo finishes first, then signature passes
  and closest scraps. `_everyone.md` lists every battle with lap numbers, so
  they can be found in the replay.
- **Career facts come from the official record** (career.py), never from this
  dataset, which is missing races in every past season. Without the official
  export they are simply left out.
"""

from __future__ import annotations

import json
import math
import re
import statistics
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Optional

from . import career
from .career import flag_takers, season_key as _season_sort_key


# --------------------------------------------------------------------------- #
# Loading
# --------------------------------------------------------------------------- #

def _load_seasons(dataset_dir: Path) -> dict[str, dict]:
    seasons_dir = dataset_dir / "seasons"
    out: dict[str, dict] = {}
    for p in sorted(seasons_dir.glob("*.json"), key=lambda p: _season_sort_key(p.stem)):
        try:
            out[p.stem] = json.loads(p.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            continue
    return out


def _ordered_season_ids(seasons: dict[str, dict]) -> list[str]:
    return sorted(seasons, key=_season_sort_key)


def _races_in_order(event: dict) -> list[tuple[str, dict]]:
    """Event races as (key, race) in chronological order (keys are '1','2',...)."""
    races = event.get("races") or {}
    return sorted(races.items(), key=lambda kv: int(kv[0]) if kv[0].isdigit() else 999)


def _is_split(sdata: dict) -> bool:
    """A split-title season awards its championship per class (S14, S24a), so
    its official positions are class positions. Combined (S18a/b) and
    single-class seasons count overall."""
    return (sdata.get("classes") or {}).get("championship") == "split"


# --------------------------------------------------------------------------- #
# Formatting helpers
# --------------------------------------------------------------------------- #

def _fmt_laptime(ms: Optional[int]) -> str:
    if not ms:
        return "—"
    s = ms / 1000.0
    return f"{int(s // 60)}:{s % 60:06.3f}"


def _fmt_gap(ms: Optional[float]) -> str:
    if ms is None:
        return "—"
    return f"{ms / 1000.0:.3f}s"


def _fmt_upto(ms: float) -> str:
    """A gap rounded UP to the tenth, so 'never more than 0.7s apart' stays true."""
    return f"{math.ceil(ms / 100.0) / 10.0:.1f}s"


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-") or "round"


def _eff_pos(entry: dict, split: bool) -> Optional[int]:
    """Class position on split-title seasons, else overall position."""
    cp = entry.get("classPosition")
    return cp if split and cp is not None else entry.get("position")


def _group(meta: dict, label: Optional[str], split: bool) -> Optional[str]:
    """Who a driver races against: their class on a split-title season, else
    the whole field (None)."""
    return (meta.get(label) or {}).get("class") if split else None


# Pace against the car's own best lap of the race. Racing laps sit within 1-3%
# of it, even in a train; an opening lap from a standing start runs ~10% slow
# (14% at the 75th percentile of qualifying-grid races). Past these, trouble.
_INCIDENT = 1.06
_OPENING_INCIDENT = 1.18
_TRUSTED_GRIDS = ("qualifying", "provided")


class _PassCheck:
    """Was a change of order a pass on merit?

    The dataset's overtakes are every change of running order, so a car that
    crashed, spun or got hit "was passed" by everyone behind it: at S26a's
    first round seven drivers were credited with passing Walnut on the lap he
    lost 50s after contact, two of them the cars he'd touched; and five with
    passing Lee on the lap 1 he lost 21s in a pile-up. A pass counts when the
    passed car's lap was close to its best lap of the race, the two cars never
    touched in that race, and, on lap 1, the grid came from qualifying. Other
    grids are inferred: the processor assumes every second race of a
    reverse-grid season is reversed, and S26a's race 2 plainly wasn't (Josie,
    "P22", led after lap 1)."""

    def __init__(self, race: dict):
        self.laps = race.get("laps") or {}
        self.touched = {frozenset((c.get("driver1"), c.get("driver2"))) for c in race.get("contacts") or []}
        self.trusted_start = race.get("gridSource") in _TRUSTED_GRIDS
        self.best = {d: min(t[1:]) for d, t in self.laps.items() if len(t) >= 3 and all(t)}

    def clean(self, driver: Optional[str], passed: Optional[str], lap: int) -> bool:
        t = self.laps.get(passed) or []
        if not driver or not passed or lap < 1 or lap > len(t) or passed not in self.best:
            return False
        if frozenset((driver, passed)) in self.touched:
            return False
        if lap == 1 and not self.trusted_start:
            return False
        return t[lap - 1] <= self.best[passed] * (_OPENING_INCIDENT if lap == 1 else _INCIDENT)


def _clean_passes(race: dict) -> list[dict]:
    check = _PassCheck(race)
    return [o for o in race.get("overtakes") or []
            if check.clean(o.get("driver"), o.get("passed"), o.get("lap") or 0)]


def _net_passes(race: dict, clean: list[dict], label: str, split: bool, after_lap: int) -> int:
    """Places won on track after `after_lap`: clean passes made, minus every
    pass suffered (being passed counts, however it happened), same group only."""
    meta = race.get("drivers") or {}
    mine = _group(meta, label, split)
    made = sum(1 for o in clean if (o.get("lap") or 0) > after_lap and o.get("driver") == label
               and _group(meta, o.get("passed"), split) == mine)
    lost = sum(1 for o in race.get("overtakes") or [] if (o.get("lap") or 0) > after_lap
               and o.get("passed") == label and _group(meta, o.get("driver"), split) == mine)
    return made - lost


# --------------------------------------------------------------------------- #
# Career / season index (built once, read per driver)
# --------------------------------------------------------------------------- #

@dataclass
class RaceRow:
    season: str
    order: tuple[int, str]       # season sort key
    venue_order: int
    venue: str
    race_key: str
    pos: Optional[int]           # overall
    eff: Optional[int]           # finishing position the league counts (class on split seasons)
    best_lap: Optional[int]


def _build_history(seasons: dict[str, dict]) -> dict[str, list[RaceRow]]:
    """driver label -> chronological list of every race row they appear in."""
    hist: dict[str, list[RaceRow]] = {}
    for sid in _ordered_season_ids(seasons):
        sdata = seasons[sid]
        key = _season_sort_key(sid)
        split = _is_split(sdata)
        for ev in sdata.get("events", []):
            vo = ev.get("venueOrder", 0)
            venue = ev.get("venue", "")
            for rk, race in _races_in_order(ev):
                for e in race.get("result") or []:
                    label = e.get("driver")
                    if not label:
                        continue
                    hist.setdefault(label, []).append(RaceRow(
                        season=sid, order=key, venue_order=vo, venue=venue,
                        race_key=rk, pos=e.get("position"), eff=_eff_pos(e, split),
                        best_lap=e.get("bestLapMs"),
                    ))
    for rows in hist.values():
        rows.sort(key=lambda r: (r.order, r.venue_order, int(r.race_key) if r.race_key.isdigit() else 999))
    return hist


def _driver_strength(hist: dict[str, list[RaceRow]]) -> dict[str, float]:
    """Mean class-aware finish across all history — lower = stronger. Used to
    judge the quality of an overtake ('you passed a front-runner')."""
    out: dict[str, float] = {}
    for label, rows in hist.items():
        effs = [r.eff for r in rows if r.eff]
        if effs:
            out[label] = sum(effs) / len(effs)
    return out


# --------------------------------------------------------------------------- #
# Lap by lap: battles and lap-1 recoveries
# --------------------------------------------------------------------------- #

_BATTLE_GAP_MS = 1000     # "within a second" at the timing line
_HOLD_MIN_LAPS = 3        # line crossings with the rival right behind
_CHASE_MIN_LAPS = 2       # line crossings right behind before the pass


@dataclass(frozen=True)
class Battle:
    """Two same-group cars within a second at consecutive timing-line crossings.
    ``driver`` is the side that came out ahead, ``rival`` the other; both get
    the story on their card, told from their own side:

    - ``held``: the front car kept the rival behind for the run and finished
      ahead of them, on the same lap. (The rival: "Chased X for N laps".)
    - ``passed``: the chaser sat right behind, passed on ``pass_lap`` (a
      clean pass, see _PassCheck), and finished ahead. (The rival: "Held off X
      for N laps".)

    Both cars must have taken the flag.
    """
    kind: str
    driver: str              # whose card gets the story
    rival: str
    race_key: str
    first_lap: int           # first crossing of the close run
    last_lap: int            # last crossing of the close run
    max_gap_ms: int
    to_flag: bool = False    # held: the run lasted to the driver's final lap
    pass_lap: Optional[int] = None

    @property
    def laps(self) -> int:
        return self.last_lap - self.first_lap + 1


def _crossings(race: dict) -> dict[str, list[int]]:
    """Race time at the end of each lap (running sum of lap times), for drivers
    whose lap list is complete. Summed laps match the server's total race time
    to within a few hundredths, so this gives the gap between any two cars at
    every crossing of the line."""
    res = {e.get("driver"): e for e in race.get("result") or [] if e.get("driver")}
    out: dict[str, list[int]] = {}
    for label, laps in (race.get("laps") or {}).items():
        e = res.get(label)
        if not e or not laps or len(laps) != e.get("laps") or not all(laps):
            continue
        total, marks = 0, []
        for ms in laps:
            total += ms
            marks.append(total)
        out[label] = marks
    return out


def _runs(laps: list[int]) -> list[list[int]]:
    """Split sorted lap numbers into runs of consecutive laps."""
    runs: list[list[int]] = []
    for n in laps:
        if runs and n == runs[-1][-1] + 1:
            runs[-1].append(n)
        else:
            runs.append([n])
    return runs


def _battles(race: dict, rk: str, split: bool) -> list[Battle]:
    """Every held-off and chased-down battle in one race (see Battle)."""
    meta = race.get("drivers") or {}
    cross = _crossings(race)
    if len(cross) < 2:
        return []
    res = {e.get("driver"): e for e in race.get("result") or [] if e.get("driver")}
    fin = {d: e.get("position") for d, e in res.items()}
    took_flag = flag_takers(race)
    check = _PassCheck(race)
    n_laps = max(len(m) for m in cross.values())

    close: dict[tuple[str, str], list[int]] = {}
    for n in range(1, n_laps + 1):
        running = sorted((d for d in cross if len(cross[d]) >= n), key=lambda d: (cross[d][n - 1], d))
        by_group: dict[Optional[str], list[str]] = {}
        for d in running:
            by_group.setdefault(_group(meta, d, split), []).append(d)
        for cars in by_group.values():
            for front, back in zip(cars, cars[1:]):
                if cross[back][n - 1] - cross[front][n - 1] <= _BATTLE_GAP_MS:
                    close.setdefault((front, back), []).append(n)

    best: dict[tuple[str, str, str], Battle] = {}
    for (front, back), laps in close.items():
        f_pos, b_pos = fin.get(front), fin.get(back)
        same_lap = res[front].get("laps") == res[back].get("laps")
        if not (f_pos and b_pos and same_lap and front in took_flag and back in took_flag):
            continue
        for run in _runs(laps):
            first, last = run[0], run[-1]
            gap = max(cross[back][n - 1] - cross[front][n - 1] for n in run)
            found: Optional[Battle] = None
            if len(run) >= _HOLD_MIN_LAPS and f_pos < b_pos:
                found = Battle("held", front, back, rk, first, last, gap,
                               to_flag=last == len(cross[front]))
            elif (len(run) >= _CHASE_MIN_LAPS and b_pos < f_pos
                    and len(cross[front]) > last and len(cross[back]) > last
                    and cross[back][last] < cross[front][last]
                    and check.clean(back, front, last + 1)):
                found = Battle("passed", back, front, rk, first, last, gap, pass_lap=last + 1)
            if found:
                k = (found.kind, found.driver, found.rival)
                if k not in best or found.laps > best[k].laps:
                    best[k] = found
    return list(best.values())


def _lap1_recovery(race: dict, rk: str, split: bool) -> dict[str, tuple[int, int, int, str]]:
    """Drivers who lost two or more places on lap 1 against a qualifying grid,
    then won three or more back ON TRACK by the flag (clean passes made minus
    passes suffered after lap 1: a car ahead retiring or crashing isn't a pass).

    Losing ground on lap 1 is the gate. Without it a reverse grid would hand
    this line to every fast car carving forward from the back, every week. And
    only a qualifying grid is known for sure (see _PassCheck).

    Returns driver -> (places won on track, position after lap 1, finish, race)."""
    if race.get("gridSource") not in _TRUSTED_GRIDS:
        return {}
    meta = race.get("drivers") or {}
    trace = {d: arr[0] for d, arr in (race.get("positions") or {}).items() if arr and arr[0]}
    took_flag = flag_takers(race)
    clean = _clean_passes(race)
    out: dict[str, tuple[int, int, int, str]] = {}
    for e in race.get("result") or []:
        me = e.get("driver")
        fin = _eff_pos(e, split)
        g = _group(meta, me, split)
        if not me or not fin or me not in trace or me not in took_flag:
            continue
        # the dataset's own running order after lap 1, narrowed to the class on a split season
        peers = [d for d in trace if _group(meta, d, split) == g]
        grid = [d for d in race.get("grid") or [] if d in peers]
        if me not in grid:
            continue
        after_lap1 = sorted(peers, key=lambda d: (trace[d], d))
        p_grid, p_lap1 = grid.index(me) + 1, after_lap1.index(me) + 1
        won = _net_passes(race, clean, me, split, after_lap=1)
        if p_lap1 - p_grid >= 2 and won >= 3 and p_lap1 - fin >= 3:
            out[me] = (won, p_lap1, fin, rk)
    return out


# --------------------------------------------------------------------------- #
# Per-weekend aggregation
# --------------------------------------------------------------------------- #

@dataclass
class Weekend:
    driver: str
    team: Optional[str] = None
    cls: Optional[str] = None                 # class label on split-title seasons, else None
    races: int = 0                            # races started this weekend
    finishes: list[int] = field(default_factory=list)  # classified finishes (retirements left out)
    finish_by_race: list[tuple[str, int]] = field(default_factory=list)  # (race_key, finish)
    field_by_race: dict[str, int] = field(default_factory=dict)  # race_key -> finishers in the driver's group
    best_finish: Optional[int] = None
    starts: list[int] = field(default_factory=list)
    net_gain: Optional[int] = None            # None when never trustworthy
    overtakes: int = 0
    overtakes_suffered: int = 0
    passes_held: list[tuple[str, str]] = field(default_factory=list)  # (passed, race_key), finished ahead
    contacts: int = 0
    cuts: int = 0
    best_lap: Optional[int] = None
    laps: int = 0
    cv: Optional[float] = None                # lap-to-lap spread, % of the lap (see _night_spread)
    lap_sd_ms: Optional[float] = None         # the same consistency in absolute terms (std-dev, ms)
    per_race_best: list[tuple[str, Optional[int]]] = field(default_factory=list)  # (race_key, bestLapMs)
    nearest: Optional[tuple[str, float, str, bool]] = None  # (rival, gap_ms, race_key, rival_ahead)
    late_charges: list[tuple[int, int, str]] = field(default_factory=list)  # (places, laps_in_segment, race_key)
    best_sectors: dict[int, int] = field(default_factory=dict)  # sector index -> best time (ms), uncut laps
    flag_push: Optional[tuple[str, int]] = None              # (race_key, final-lap best-lap ms)
    streak: Optional[tuple[int, float, str]] = None          # (laps, spread_s, race_key)
    laps_led: list[tuple[str, int]] = field(default_factory=list)  # (race_key, laps) in races not won
    battles: list[Battle] = field(default_factory=list)      # battles this driver came out ahead in
    battles_against: list[Battle] = field(default_factory=list)  # battles where this driver was the rival
    recovery: Optional[tuple[int, int, int, str]] = None     # (places won, after-lap-1, finish, race_key)


# A racing lap this much slower than the driver's best lap of that race had an
# incident: ~12s on a 2-minute lap, a spin, an off or contact. In our races 81%
# of racing laps are within 5% of the best; ordinary mistakes stay in, because
# they ARE consistency. (The result files can't say: contacts carry no lap
# number and cuts are never logged.)
_INCIDENT_LAP = 1.10
_MIN_COMPARISONS = 3   # lap-to-lap comparisons a night needs before it's quoted


def _race_spread(laps: list[int]) -> Optional[tuple[float, float, int]]:
    """One race's lap-to-lap spread, ready to combine with the night's other
    races: (sum of squared deviations as a share of the race's mean lap, the
    same in ms^2, comparisons = laps kept - 1). Drops the standing-start lap,
    then incident laps (see _INCIDENT_LAP), measured against the best racing
    lap: with 2-4 racing laps a median gets dragged by the very lap it's
    judging. A race with one clean racing lap (a 2-lap race) has nothing to
    compare and adds nothing."""
    racing = [x for x in laps[1:] if x]
    if not racing:
        return None
    best = min(racing)
    kept = [x for x in racing if x <= best * _INCIDENT_LAP]
    if len(kept) < 2:
        return None
    mean = statistics.mean(kept)
    return (sum(((x - mean) / mean) ** 2 for x in kept), sum((x - mean) ** 2 for x in kept),
            len(kept) - 1)


def _night_spread(per_race_laps: list[list[int]]) -> Optional[tuple[float, float]]:
    """Consistency for the night as (spread %, spread ms): laps compared within
    each race, then combined across the night's races, so 3-lap races still
    count. (Comparing within races keeps race-to-race differences, like
    traffic on a reverse grid, out of it. The old per-race average needed 3+
    laps after the start, and measuring spread from that few laps race by race
    makes everyone look steadier than they are.) Quoted from _MIN_COMPARISONS
    comparisons up: one 5-lap race, or three 3-lap races."""
    rel = sq = 0.0
    comparisons = 0
    for laps in per_race_laps:
        spread = _race_spread(laps)
        if spread:
            rel += spread[0]
            sq += spread[1]
            comparisons += spread[2]
    if comparisons < _MIN_COMPARISONS:
        return None
    return (rel / comparisons) ** 0.5 * 100, (sq / comparisons) ** 0.5


def _nearest_rival(race: dict, label: str, split: bool,
                   took_flag: Optional[set[str]] = None) -> Optional[tuple[str, float, bool]]:
    """Closest finisher to `label` in the same group (class on a split season),
    on the same lap count, both having taken the flag (two cars that retired
    together aren't a scrap).

    Returns (rival, gap_ms, rival_ahead) — ``rival_ahead`` is True when the rival
    finished in front (so the driver was *behind* them), False when the driver
    held the rival off. Direction matters: never tell someone they finished
    "behind" a driver they actually beat.
    """
    meta = race.get("drivers") or {}
    mine = _group(meta, label, split)
    took_flag = flag_takers(race) if took_flag is None else took_flag
    if label not in took_flag:
        return None
    result = [e for e in (race.get("result") or [])
              if e.get("position") and _group(meta, e.get("driver"), split) == mine
              and e.get("driver") in took_flag]
    result.sort(key=lambda e: e["position"])
    idx = next((i for i, e in enumerate(result) if e.get("driver") == label), None)
    if idx is None:
        return None
    me = result[idx]
    best: Optional[tuple[str, float, bool]] = None
    for j in (idx - 1, idx + 1):
        if 0 <= j < len(result):
            other = result[j]
            if (other.get("laps") == me.get("laps")
                    and other.get("totalTimeMs") and me.get("totalTimeMs")):
                gap = abs(other["totalTimeMs"] - me["totalTimeMs"])
                if best is None or gap < best[1]:
                    best = (other["driver"], gap, j < idx)  # j<idx → rival ahead
    return best


def _late_charge(race: dict, label: str, split: bool,
                 clean: Optional[list[dict]] = None) -> Optional[tuple[int, int]]:
    """Places won on track over the final third of a race: clean passes made
    minus passes suffered (same group). Grid-independent, and a car ahead
    retiring or crashing isn't a pass, so it can't inflate the charge (it used
    to: S26a's Alfred and Joyce "gained 2 spots" from a car stopping and one
    losing a minute). Returns (places, laps in the final third) or None."""
    trace = [p for p in ((race.get("positions") or {}).get(label) or []) if p]
    if len(trace) < 4:
        return None
    start = max(1, (len(trace) * 2) // 3)   # the last lap before the final third
    gain = _net_passes(race, _clean_passes(race) if clean is None else clean, label, split, after_lap=start)
    return (gain, len(trace) - start) if gain > 0 else None


def _best_sectors(sector_laps: list[list], cut_laps: list[int]) -> dict[int, int]:
    """Best (fastest) time per sector index, from laps with no cut: a sector
    time set while cutting the track isn't one to celebrate."""
    best: dict[int, int] = {}
    for n, lap in enumerate(sector_laps):
        if n < len(cut_laps) and cut_laps[n]:
            continue
        for i, ms in enumerate(lap or []):
            if ms:
                best[i] = ms if i not in best else min(best[i], ms)
    return best


def _flag_push(laps: list[int]) -> Optional[int]:
    """The best-lap-on-the-last-lap check. Returns the final lap time (ms) when,
    ignoring the out-lap, the driver's quickest lap of the race was the last one
    they completed — they were still finding time at the flag. None otherwise."""
    clean = [x for x in laps if x]
    if len(clean) < 4:
        return None
    racing = clean[1:]                     # drop the out-lap
    return racing[-1] if racing[-1] == min(racing) else None


def _consistency_streak(laps: list[int], window_s: float = 0.3) -> Optional[tuple[int, float]]:
    """Longest run of consecutive laps whose spread (max-min) stays within
    ``window_s`` seconds, after dropping the out-lap and >120%-median outliers.
    Returns (streak length, spread in seconds) for the tightest such run of >=4,
    else None."""
    clean = [x for x in laps if x]
    if len(clean) < 4:
        return None
    med = statistics.median(clean)
    racing = [x for i, x in enumerate(clean) if i != 0 and x <= 1.2 * med]
    if len(racing) < 4:
        return None
    win_ms = window_s * 1000
    best: Optional[tuple[int, float]] = None
    i = 0
    n = len(racing)
    while i < n:
        j = i
        while j < n and max(racing[i:j + 1]) - min(racing[i:j + 1]) <= win_ms:
            j += 1
        run = j - i
        if run >= 4:
            spread = (max(racing[i:j]) - min(racing[i:j])) / 1000.0
            if best is None or run > best[0]:
                best = (run, spread)
        i = max(i + 1, j)
    return best


def _aggregate_weekend(event: dict, split: bool = False) -> dict[str, Weekend]:
    races = _races_in_order(event)
    W: dict[str, Weekend] = {}

    def w(label: str) -> Weekend:
        if label not in W:
            W[label] = Weekend(driver=label)
        return W[label]

    per_race_laps: dict[str, list[list[int]]] = {}
    net_seen: dict[str, bool] = {}

    for rk, race in races:
        result = race.get("result") or []
        finish_pos = {e["driver"]: e.get("position") for e in result if e.get("driver")}
        drivers_meta = race.get("drivers") or {}
        grid = race.get("grid") or []
        pc = race.get("positionChanges")
        overtakes = race.get("overtakes") or []
        contacts = race.get("contacts") or []
        cuts = race.get("cuts") or {}
        laps_map = race.get("laps") or {}
        took_flag = flag_takers(race)
        clean = _clean_passes(race)

        def group(d: Optional[str]) -> Optional[str]:
            return _group(drivers_meta, d, split)

        # classified finishers per group, to tell a podium from just finishing
        field_size: dict[Optional[str], int] = {}
        for e in result:
            if e.get("driver") in took_flag and _eff_pos(e, split):
                field_size[group(e["driver"])] = field_size.get(group(e["driver"]), 0) + 1

        for e in result:
            label = e.get("driver")
            if not label:
                continue
            ww = w(label)
            ww.races += 1
            ep = _eff_pos(e, split)
            # a retirement is listed in the result too, ranked by laps: in a small
            # class it could sit "on the podium", so it's no finish to celebrate
            if ep and label in took_flag:
                ww.finishes.append(ep)
                ww.finish_by_race.append((rk, ep))
                ww.field_by_race[rk] = field_size.get(group(label), 0)
            if e.get("bestLapMs"):
                ww.best_lap = e["bestLapMs"] if ww.best_lap is None else min(ww.best_lap, e["bestLapMs"])
            ww.per_race_best.append((rk, e.get("bestLapMs")))
            if drivers_meta.get(label, {}).get("team"):
                ww.team = drivers_meta[label]["team"]
            if split and drivers_meta.get(label, {}).get("class"):
                ww.cls = drivers_meta[label]["class"]

        for i, label in enumerate(grid):
            w(label).starts.append(i + 1)

        if pc:
            for label, ch in pc.items():
                if ch and ch.get("net") is not None:
                    ww = w(label)
                    ww.net_gain = (ww.net_gain or 0) + ch["net"]
                    net_seen[label] = True

        # Only clean passes count (see _PassCheck): not a car that crashed, spun
        # or was hit, and not lap-1 swaps off an inferred grid. That also drops
        # the reverse-grid lap-1 rush: in S26a's first round 280 of the 374
        # recorded passes in the two reverse races were lap-1 swaps.
        for o in clean:
            drv, passed = o.get("driver"), o.get("passed")
            w(drv).overtakes += 1
            # a "signature" pass counts only over a same-group rival the driver
            # then finished ahead of, with the rival taking the flag too
            if (group(drv) == group(passed) and finish_pos.get(drv) and finish_pos.get(passed)
                    and finish_pos[drv] < finish_pos[passed] and passed in took_flag):
                w(drv).passes_held.append((passed, rk))
        for o in overtakes:
            if o.get("passed"):
                w(o["passed"]).overtakes_suffered += 1

        for c in contacts:
            for k in ("driver1", "driver2"):
                if c.get(k):
                    w(c[k]).contacts += 1

        for label, arr in cuts.items():
            w(label).cuts += sum(x for x in arr if x)

        for label, arr in laps_map.items():
            per_race_laps.setdefault(label, []).append([x for x in arr if x])

        positions_map = race.get("positions") or {}
        sectors_map = race.get("sectors") or {}
        eff_by = {e["driver"]: _eff_pos(e, split) for e in result if e.get("driver")}
        # laps led, in races the driver didn't win (a winner's card already says it)
        for label, arr in positions_map.items():
            led = sum(1 for p in arr if p == 1)
            if led and eff_by.get(label) != 1:
                w(label).laps_led.append((rk, led))
        for label, arr in laps_map.items():
            ww = w(label)
            charge = _late_charge(race, label, split, clean)
            if charge:
                ww.late_charges.append((charge[0], charge[1], rk))
            # best sector times: fastest per sector index across the weekend, uncut laps only
            for i, ms in _best_sectors(sectors_map.get(label) or [], cuts.get(label) or []).items():
                if ms and (i not in ww.best_sectors or ms < ww.best_sectors[i]):
                    ww.best_sectors[i] = ms
            # pushed to the flag: quickest lap of the race was the final one
            # (only for a car that took the flag: otherwise it wasn't the final lap)
            push = _flag_push(arr) if label in took_flag else None
            if push and (ww.flag_push is None or push < ww.flag_push[1]):
                ww.flag_push = (rk, push)
            # consistency streak: longest tight run of the weekend
            streak = _consistency_streak(arr)
            if streak and (ww.streak is None or streak[0] > ww.streak[0]):
                ww.streak = (streak[0], streak[1], rk)

        # nearest rival: keep the tightest across the weekend
        for label in finish_pos:
            near = _nearest_rival(race, label, split, took_flag)
            if near:
                ww = w(label)
                if ww.nearest is None or near[1] < ww.nearest[1]:
                    ww.nearest = (near[0], near[1], rk, near[2])

        for b in _battles(race, rk, split):
            w(b.driver).battles.append(b)
            w(b.rival).battles_against.append(b)
        for label, rec in _lap1_recovery(race, rk, split).items():
            ww = w(label)
            # most places won on track; then the bigger climb from lap 1
            if ww.recovery is None or (rec[0], rec[1] - rec[2]) > (ww.recovery[0], ww.recovery[1] - ww.recovery[2]):
                ww.recovery = rec

    # Only drivers in a race result raced. A name that turns up only in the grid
    # (qualified, didn't start: S4, S8, S10 have one each) or in someone else's
    # data would otherwise get a card for a night they didn't race.
    W = {label: ww for label, ww in W.items() if ww.races}
    for label, ww in W.items():
        ww.net_gain = ww.net_gain if net_seen.get(label) else None
        ww.best_finish = min(ww.finishes) if ww.finishes else None
        races_laps = per_race_laps.get(label, [])
        ww.laps = sum(len(r) for r in races_laps)
        spread = _night_spread(races_laps)
        ww.cv, ww.lap_sd_ms = spread if spread else (None, None)
    return W


# --------------------------------------------------------------------------- #
# Anecdotes
# --------------------------------------------------------------------------- #

@dataclass
class Anecdote:
    kind: str
    category: str   # progress | competence | relatedness | milestone | distinction | floor
    impact: float
    text: str
    rival: Optional[str] = None   # battle lines: who it was against...
    race: Optional[str] = None    # ...and in which race


# Count-based impacts grow with field size (a 22-car reverse grid racks up 40+
# passes), so they're capped under a win (91) and under a podium or career-best
# finish (90): the result always leads the card, the pass count supports it.
_BELOW_WIN = 89

# Lines about a duel with one rival. Two per card at most (J's call): the rest
# of a busy night's battles are still listed in _everyone.md. Multi-lap battles
# go first (J wants them on the cards), then a close finish, then a lone pass
# or the closest scrap.
_BATTLES = frozenset({"battle_held", "battle_pass", "battle_chase", "battle_defend"})
BATTLE_KINDS = _BATTLES | {"photo_finish", "signature_pass", "close_battle"}
_MAX_BATTLE_LINES = 2


def _season_before(rows: list[RaceRow], sid: str, target_vo: int) -> list[RaceRow]:
    return [r for r in rows if r.season == sid and r.venue_order < target_vo]


def _cohort(W: dict[str, Weekend]) -> set[str]:
    """The pack: everyone whose weekend-best finish is outside the top 3 (class
    top 3 on a split season)."""
    return {d for d, ww in W.items() if (ww.best_finish or 99) > 3}


def _span(b: Battle) -> str:
    if b.to_flag and b.first_lap == 1:
        return f"all {b.laps} laps of race {b.race_key}"
    if b.to_flag:
        return f"the last {b.laps} laps of race {b.race_key}"
    return f"{b.laps} laps in race {b.race_key}"


def _battle_anecdote(b: Battle) -> Anecdote:
    """The battle told by the side that came out ahead."""
    if b.kind == "held":
        return Anecdote("battle_held", "competence", min(56 + 3 * b.laps, 74),
                        f"Kept {b.rival} behind for {_span(b)} — never more than "
                        f"{_fmt_upto(b.max_gap_ms)} apart.",
                        rival=b.rival, race=b.race_key)
    return Anecdote("battle_pass", "competence", min(56 + 3 * b.laps, 74),
                    f"Passed {b.rival} on lap {b.pass_lap} of race {b.race_key} after chasing "
                    f"within a second for {b.laps} laps.",
                    rival=b.rival, race=b.race_key)


def _battle_anecdote_against(b: Battle) -> Anecdote:
    """The same battle told by the other side: still a fight worth naming."""
    if b.kind == "held":
        return Anecdote("battle_chase", "competence", min(52 + 3 * b.laps, 70),
                        f"Chased {b.driver} for {_span(b)} — never more than "
                        f"{_fmt_upto(b.max_gap_ms)} behind.",
                        rival=b.driver, race=b.race_key)
    return Anecdote("battle_defend", "competence", min(52 + 3 * b.laps, 70),
                    f"Held off {b.driver} for {b.laps} laps in race {b.race_key} — never more "
                    f"than {_fmt_upto(b.max_gap_ms)} apart.",
                    rival=b.driver, race=b.race_key)


def _cap_battles(out: list[Anecdote]) -> list[Anecdote]:
    """Keep _MAX_BATTLE_LINES battle lines: multi-lap battles first, then a
    close finish, then a lone pass or the closest scrap (strongest first
    within each)."""
    def rank(a: Anecdote) -> tuple[int, float]:
        return (0 if a.kind in _BATTLES else 1 if a.kind == "photo_finish" else 2, -a.impact)
    duels = sorted((a for a in out if a.kind in BATTLE_KINDS), key=rank)
    dropped = {id(a) for a in duels[_MAX_BATTLE_LINES:]}
    return [a for a in out if id(a) not in dropped]


def build_anecdotes(
    label: str,
    ww: Weekend,
    hist: list[RaceRow],
    strength: dict[str, float],
    W: dict[str, Weekend],
    cohort: set[str],
    sid: str,
    target_vo: int,
    venue: str,
    field_size: int,
    reverse_grid: bool = False,
    extra: Iterable[Anecdote] = (),
    season_effs: Optional[list[int]] = None,
    n_races: int = 0,
    complete: bool = True,
) -> list[Anecdote]:
    """`extra` carries facts built elsewhere (career milestones, season pace).
    `season_effs` overrides this season's earlier finishes with the official
    record when it's available. `n_races` is how many races the night had (a
    sweep means winning all of them, not just the ones the driver started).
    `complete` is False when the dataset is missing some of the night's races:
    then there's no lap total to quote."""
    out: list[Anecdote] = []
    best = ww.best_finish
    extra = list(extra)
    announced = {a.kind for a in extra}
    cls = ww.cls

    # --- Milestones --------------------------------------------------------- #
    # NOTE: career milestones (first podium, 100th start, career-best...) are NOT
    # built from this dataset: it's missing races in every past season, so on its
    # own it called Chris's win a "career first" when he already had four. They
    # come from the official record via career.py and arrive in `extra`.
    if best is not None:
        # A result counts only when it beat someone: a win needs a rival, a
        # podium a fourth finisher in the group (S24a's Hypercar class often had
        # three cars, so P3 there was just finishing).
        def field(rk: str) -> int:
            return ww.field_by_race.get(rk, 99)
        # a win/sweep is the story of the weekend — it outranks places-gained,
        # so a reverse-grid winner never headlines "recovered from the back".
        wins = sum(1 for rk, p in ww.finish_by_race if p == 1 and field(rk) >= 2)
        if wins > 1 and wins == (n_races or ww.races):
            txt = (f"Clean sweep of {cls} — won all {wins} races at {venue}." if cls
                   else f"Clean sweep — won all {wins} races at {venue}.")
            out.append(Anecdote("sweep", "milestone", 96, txt))
        elif wins > 1:
            txt = f"{wins} {cls} class wins at {venue}." if cls else f"{wins} race wins at {venue}."
            out.append(Anecdote("wins", "milestone", 91, txt))
        elif wins == 1 and not announced & career.ANNOUNCES_WIN:
            txt = f"{cls} class win at {venue}." if cls else f"Race win — P1 at {venue}."
            out.append(Anecdote("win", "milestone", 91, txt))
        # podiums without a win (a winner's line already covers their weekend).
        # A lone podium that a career fact already names would only repeat it.
        pods = [(rk, p) for rk, p in ww.finish_by_race if p <= 3 and field(rk) >= 4]
        if pods and wins == 0 and not (len(pods) == 1 and announced & career.ANNOUNCES_PODIUM):
            kind = f"{cls} class podium" if cls else "Podium"
            if len(pods) == 1:
                txt = f"{kind} in race {pods[0][0]} — P{pods[0][1]}."
            else:
                txt = f"{len(pods)} {kind.lower() if not cls else kind}s at {venue}."
            out.append(Anecdote("podium", "milestone", 90, txt))
        # season-best-so-far (official earlier rounds when available, else
        # on-track), from a finish that beat another finisher: last place in a
        # small field isn't a best result
        if season_effs is None:
            season_effs = [r.eff for r in _season_before(hist, sid, target_vo) if r.eff]
        beat = [p for rk, p in ww.finish_by_race if p < field(rk)]
        if season_effs and beat and min(beat) < min(season_effs):
            out.append(Anecdote("season_best", "milestone", 78,
                                f"Best result of {sid} so far — P{min(beat)}."))

    # --- Progress ----------------------------------------------------------- #
    # Grid-relative movement (places gained from the start) is meaningless on a
    # reverse grid: the fast car starts last and "gains" the most while a
    # midfielder who earned a front slot "loses" places. So on reverse-grid
    # seasons we drop it entirely and lean on the grid-independent late-race
    # charge and lap-1 recovery below, which count passes made after the start.
    avg_start = statistics.mean(ww.starts) if ww.starts else None
    if (not reverse_grid and ww.net_gain and ww.net_gain > 0
            and (avg_start is None or avg_start > field_size * 0.33)):
        out.append(Anecdote("places_gained", "progress", min(55 + ww.net_gain * 2, _BELOW_WIN),
                            f"Net +{ww.net_gain} {'place' if ww.net_gain == 1 else 'places'} "
                            f"across the weekend."))
    recovery_race = None
    if ww.recovery:
        won, after_lap1, fin, rk = ww.recovery
        tag = f" ({cls} class)" if cls else ""
        out.append(Anecdote("recovery", "progress", min(50 + won * 3, _BELOW_WIN),
                            f"Recovered from P{after_lap1} after lap 1 to P{fin} at the flag "
                            f"in race {rk}{tag}."))
        recovery_race = rk
    # the biggest late charge, unless it's the race the recovery already tells
    charges = [c for c in ww.late_charges if c[2] != recovery_race]
    if charges:
        gain, tail, rk = max(charges, key=lambda c: (c[0], -int(c[2]) if c[2].isdigit() else 0))
        out.append(Anecdote("late_charge", "progress", min(50 + gain * 3, _BELOW_WIN),
                            f"Late-race charge — gained {gain} {'spot' if gain == 1 else 'spots'} "
                            f"in the last {tail} {'lap' if tail == 1 else 'laps'} of race {rk}."))
    # found time through the day: the first race's best lap vs the fastest lap set
    # in any LATER race. Not the last race's best: a later race can be slower for
    # reasons that aren't pace (reverse-grid traffic, a messy race), so comparing
    # to it under-reported the gain or hid it entirely.
    reals = [(rk, ms) for rk, ms in ww.per_race_best if ms]
    if len(reals) >= 2:
        first_rk, first_ms = reals[0]
        best_rk, best_ms = min(reals[1:], key=lambda x: x[1])
        if first_ms - best_ms >= 300:
            out.append(Anecdote("built_in", "progress", 47,
                                f"Found time through the day: best lap {_fmt_laptime(first_ms)} "
                                f"(race {first_rk}) → {_fmt_laptime(best_ms)} (race {best_rk})."))
    if ww.flag_push:
        rk, ms = ww.flag_push
        out.append(Anecdote("flag_push", "progress", 44,
                            f"Pushing to the flag — quickest lap of race {rk} came on the "
                            f"final lap ({_fmt_laptime(ms)})."))
    # NOTE: no "personal-best lap at this venue" anecdote. The car changes every
    # season, so lap times aren't comparable across a driver's history — a faster
    # car in a later season would read as a false "personal best". Within-weekend
    # lap improvement ("found time", same car/track) is the honest version above.

    # --- Competence --------------------------------------------------------- #
    # battles, both sides: the longest run per kind+rival+race. A battle that
    # ended with the same finishing order absorbs the finish-line gap to that
    # rival in that race (see Relatedness): keyed by (rival finished ahead?,
    # rival, race).
    duel_lines: dict[tuple[str, str, str], Anecdote] = {}
    at_flag: dict[tuple[bool, str, str], Anecdote] = {}
    for b in sorted(ww.battles, key=lambda b: (-b.laps, b.max_gap_ms, b.race_key)):
        key = (b.kind, b.rival, b.race_key)
        if key not in duel_lines:
            duel_lines[key] = _battle_anecdote(b)
            if b.kind == "held":
                at_flag.setdefault((False, b.rival, b.race_key), duel_lines[key])
    for b in sorted(ww.battles_against, key=lambda b: (-b.laps, b.max_gap_ms, b.race_key)):
        key = ("against-" + b.kind, b.driver, b.race_key)
        if key not in duel_lines:
            duel_lines[key] = _battle_anecdote_against(b)
            if b.kind == "held":
                at_flag.setdefault((True, b.driver, b.race_key), duel_lines[key])
    out.extend(duel_lines.values())
    if ww.passes_held:
        # the biggest scalp held to the flag, unless a battle line already tells that pass
        told = {(k[1], k[2]) for k in duel_lines if k[0] == "passed"}
        fresh = [p for p in ww.passes_held if p not in told]
        if fresh:
            passed, rk = max(fresh, key=lambda p: -strength.get(p[0], 99))  # stronger rival = better scalp
            out.append(Anecdote("signature_pass", "competence", 62,
                                f"Passed {passed} in race {rk} and finished ahead.",
                                rival=passed, race=rk))
    if ww.overtakes >= 3:
        out.append(Anecdote("overtakes", "competence", min(50 + ww.overtakes * 1.2, _BELOW_WIN),
                            f"{ww.overtakes} on-track passes across the weekend."))
    if ww.laps_led:
        total = sum(n for _, n in ww.laps_led)
        rks = [rk for rk, _ in ww.laps_led]
        where = (f"race {rks[0]}" if len(rks) == 1
                 else "races " + ", ".join(rks[:-1]) + f" and {rks[-1]}")
        out.append(Anecdote("laps_led", "competence", min(58 + total, 68),
                            f"Led {total} {'lap' if total == 1 else 'laps'} of {where}."))
    # Contact only. The result files have never logged a cut (0 of 17,430 laps:
    # track limits are off), so "no cut corners" would claim what nobody measured.
    if ww.contacts == 0 and ww.laps >= 5:
        out.append(Anecdote("clean", "competence", 45,
                            f"Clean weekend — no contact with another car in {ww.laps} laps."))
    if ww.cv is not None:
        sd_s = (ww.lap_sd_ms or 0) / 1000.0
        if ww.cv <= 1.5:
            out.append(Anecdote("consistency", "competence", 48,
                                f"Metronomic pace — lap-time spread {ww.cv:.1f}% (±{sd_s:.2f}s)."))
        else:
            # shown for EVERY driver as a neutral data point (per request); low
            # impact so it sits at the bottom, never as a headline.
            out.append(Anecdote("consistency_data", "data", 8,
                                f"Lap consistency: {ww.cv:.1f}% (±{sd_s:.2f}s)."))
    if ww.streak and ww.streak[0] >= 4:
        laps_n, spread, rk = ww.streak
        out.append(Anecdote("streak", "competence", 46,
                            f"{laps_n} laps inside {spread:.2f}s of each other in race {rk}."))

    # --- Relatedness -------------------------------------------------------- #
    if ww.nearest:
        rival, gap, rk, rival_ahead = ww.nearest
        tight = max(0.0, 30.0 - min(gap / 1000.0, 3.0) * 10.0)
        held = at_flag.get((rival_ahead, rival, rk))
        if held is not None:
            # the same duel, decided at the line: one line, not two
            photo = " — a photo finish" if gap <= 200 else ""
            held.text = held.text[:-1] + f", {_fmt_gap(gap)} at the flag{photo}."
            held.impact = max(held.impact, 60 + tight if gap <= 500 else 34 + tight)
        elif gap <= 500:
            # "photo finish" only when it really was one
            if not rival_ahead:
                text = f"Held off {rival} by {_fmt_gap(gap)} at the line (race {rk})."
            elif gap <= 200:
                text = f"Photo finish: {_fmt_gap(gap)} behind {rival} at the line (race {rk})."
            else:
                text = f"Just {_fmt_gap(gap)} behind {rival} at the line (race {rk})."
            out.append(Anecdote("photo_finish", "relatedness", 60 + tight, text, rival=rival, race=rk))
        elif gap <= 3000:
            # past three seconds it isn't a scrap any more
            out.append(Anecdote("close_battle", "relatedness", 34 + tight,
                                f"Closest scrap: {_fmt_gap(gap)} to {rival} (race {rk}).",
                                rival=rival, race=rk))
    if ww.team:
        mates = [d for d, o in W.items() if o.team == ww.team and o.cls == cls]
        bests = sorted((W[d].best_finish or 99) for d in mates)
        if len(mates) >= 2 and best is not None and best == bests[0] and bests[1] != best:
            out.append(Anecdote("team_top", "relatedness", 42,
                                f"Top finisher for {ww.team} this round."))

    # --- Distinction (cohort-scoped crowns) --------------------------------- #
    # Needs three or more in the pack: "most passes in the midfield" means nothing
    # when the midfield is one car (S24a's Hypercar class had one non-podium car).
    peers = [d for d in cohort if W[d].cls == cls]   # same class on a split season
    if label in cohort and len(peers) >= 3:
        where = f"the {cls} midfield" if cls else "the midfield"

        def crown(values: dict[str, Any], mine: Any, best_fn) -> Optional[str]:
            """'Most'/'Joint-most' style prefix when `mine` is the best value."""
            if mine is None or not values:
                return None
            top = best_fn(values.values())
            if mine != top:
                return None
            return "joint" if sum(1 for v in values.values() if v == top) > 1 else "sole"

        c = crown({d: W[d].overtakes for d in peers}, ww.overtakes, max)
        if c and ww.overtakes >= 3:
            out.append(Anecdote("pack_overtakes", "distinction", 52,
                                f"{'Joint-most' if c == 'joint' else 'Most'} on-track passes in "
                                f"{where} ({ww.overtakes})."))
        # grid-relative crown suppressed on reverse grids (see Progress note)
        if not reverse_grid and (ww.net_gain or 0) > 0:
            c = crown({d: (W[d].net_gain or 0) for d in peers}, ww.net_gain, max)
            if c:
                out.append(Anecdote("pack_mover", "distinction", 53,
                                    f"{'Joint-biggest' if c == 'joint' else 'Biggest'} climber in "
                                    f"{where} (+{ww.net_gain})."))
        # fastest lap of anyone in the pack (self/cohort-relative, grid-agnostic)
        c = crown({d: W[d].best_lap for d in peers if W[d].best_lap}, ww.best_lap, min)
        if c:
            out.append(Anecdote("pack_fastlap", "distinction", 54,
                                f"{'Joint-fastest' if c == 'joint' else 'Fastest'} lap of anyone in "
                                f"{where} ({_fmt_laptime(ww.best_lap)})."))
        # fastest through a sector, cohort-scoped
        for i, ms in sorted(ww.best_sectors.items()):
            rivals = {d: W[d].best_sectors[i] for d in peers if W[d].best_sectors.get(i)}
            c = crown(rivals, ms, min)
            if c and len(rivals) >= 2:
                out.append(Anecdote(f"pack_sector{i}", "distinction", 50,
                                    f"{'Joint-fastest' if c == 'joint' else 'Fastest'} through "
                                    f"Sector {i + 1} in {where} ({_fmt_gap(ms)})."))
                break   # one sector crown is enough — don't wall the card

    out.extend(extra)

    # --- Floor (always resolvable) ------------------------------------------ #
    # Tenure ("100th start") is counted by career.py from the official record;
    # this dataset starts at S4 and has gaps, so it would fire on the wrong race.
    if ww.laps and complete:
        out.append(Anecdote("laps", "floor", 15,
                            f"{ww.laps} racing {'lap' if ww.laps == 1 else 'laps'} this weekend."))
    if not out:
        out.append(Anecdote("raced", "floor", 5, f"On the grid at {venue}."))
    return _cap_battles(out)


def _season_pace(sdata: dict, upto_vo: int) -> dict[str, dict[int, float]]:
    """driver -> {venue_order: best-lap gap (%) to that night's fastest lap in
    their class}, for each round of the season up to `upto_vo`. Within a season
    everyone keeps the same car, so the gap compares round to round (raw lap
    times don't, across tracks or seasons)."""
    out: dict[str, dict[int, float]] = {}
    for ev in sdata.get("events") or []:
        vo = ev.get("venueOrder", 0)
        if vo > upto_vo:
            continue
        best: dict[str, int] = {}
        cls: dict[str, Optional[str]] = {}
        for _, race in _races_in_order(ev):
            meta = race.get("drivers") or {}
            for e in race.get("result") or []:
                d, ms = e.get("driver"), e.get("bestLapMs")
                if d and ms:
                    best[d] = min(best.get(d, ms), ms)
                    cls[d] = (meta.get(d) or {}).get("class")
        fastest: dict[Optional[str], int] = {}
        for d, ms in best.items():
            fastest[cls[d]] = min(fastest.get(cls[d], ms), ms)
        for d, ms in best.items():
            out.setdefault(d, {})[vo] = (ms / fastest[cls[d]] - 1) * 100
    return out


def _pace_fact(gaps: Optional[dict[int, float]], target_vo: int,
               cls: Optional[str] = None) -> Optional[Anecdote]:
    """Closest to the front this season. Skips gaps that print as 0.0% (that's
    setting the fastest lap, not closing in) and needs a 0.1-point gain, so two
    gaps that print the same never read as progress. On a multi-class season
    the gap is to the fastest lap in the driver's class, and the line says so
    (a GT3 "0.3% off the night's fastest" was really 13.7% off a Hypercar)."""
    if not gaps or target_vo not in gaps:
        return None
    now = gaps[target_vo]
    earlier = [g for vo, g in gaps.items() if vo < target_vo]
    if earlier and 0.05 <= now <= min(earlier) - 0.1:
        ref = f"the fastest {cls} lap of the night" if cls else "the night's fastest"
        return Anecdote("pace_season", "progress", 64,
                        f"Closest to the pace this season — best lap {now:.1f}% off {ref}.")
    return None


_FILLER = frozenset({"floor", "data"})   # true but routine: never promoted into the top three


def _rank(anecdotes: list[Anecdote]) -> tuple[Optional[Anecdote], list[Anecdote], list[Anecdote]]:
    """headline, supports (<=2, distinct categories), more. A filler line
    ("20 racing laps") is never a support: it used to jump above much stronger
    lines just for being a different category, and --short then cut those."""
    ordered = sorted(anecdotes, key=lambda a: a.impact, reverse=True)
    if not ordered:
        return None, [], []
    headline = ordered[0]
    supports: list[Anecdote] = []
    used_cat = {headline.category}
    rest: list[Anecdote] = []
    for a in ordered[1:]:
        if len(supports) < 2 and a.category not in used_cat and a.category not in _FILLER:
            supports.append(a)
            used_cat.add(a.category)
        else:
            rest.append(a)
    return headline, supports, rest


# --------------------------------------------------------------------------- #
# Rendering
# --------------------------------------------------------------------------- #

SHORT_LINES = 5   # `--short`: the top lines only


def _render_card(driver: str, sid: str, venue: str, date: str,
                 headline: Anecdote, supports: list[Anecdote], more: list[Anecdote],
                 limit: Optional[int] = None, notes: Iterable[str] = ()) -> str:
    lines = [f"# {driver} — {sid} · {venue} · {date}", ""]
    for n in notes:                     # league notes about this driver: never cut by --short
        lines.extend([f"_{n}_", ""])
    bullets = [headline, *supports, *more]
    for a in bullets[:limit] if limit else bullets:
        lines.append(f"- {a.text}")
    return "\n".join(lines) + "\n"


def _battle_line(b: Battle) -> str:
    """A battle for the replay hunt: race, lap range, who and what."""
    if b.kind == "held":
        return (f"Race {b.race_key}, laps {b.first_lap}–{b.last_lap}: {b.driver} kept {b.rival} "
                f"behind{' to the flag' if b.to_flag else ''} "
                f"(never more than {_fmt_upto(b.max_gap_ms)} apart).")
    return (f"Race {b.race_key}, laps {b.first_lap}–{b.pass_lap}: {b.driver} chased {b.rival} "
            f"within a second and passed on lap {b.pass_lap}.")


def _render_everyone(sid: str, venue: str, date: str,
                     cards: list[tuple[str, Anecdote, list[Anecdote]]],
                     milestones: list[tuple[str, Anecdote]] = (),
                     notes: list[str] = (),
                     battles: list[Battle] = ()) -> str:
    lines = [f"# {sid} · {venue} · {date} — Weekend cards", "",
             "_On-track results; official standings and penalties may differ._", ""]
    if milestones or notes:
        lines.append("## Milestones")
        lines.append("")
        for n in notes:
            lines.extend([f"_{n}_", ""])
        lines.extend(f"- {d}: {a.text}" for d, a in milestones)
        lines.append("")
    if battles:
        lines.extend(["## Battles", "",
                      "_Within a second at the timing line, lap after lap. Lap numbers are for "
                      "finding them in the replay._", ""])
        lines.extend(f"- {_battle_line(b)}" for b in battles)
        lines.append("")
    for driver, headline, supports in cards:
        lines.append(f"## {driver}")
        lines.append(f"**{headline.text}**")
        for s in supports:
            lines.append(f"- {s.text}")
        lines.append("")
    return "\n".join(lines) + "\n"


def _render_midfield(sid: str, venue: str, date: str,
                     W: dict[str, Weekend], cohort: set[str],
                     firsts: list[tuple[str, Anecdote]], reverse_grid: bool = False,
                     notes: Iterable[str] = ()) -> str:
    # Closest battles — one row per pair (dedupe A-vs-B / B-vs-A), genuinely tight only.
    # Iterate in a fixed order: a set's order changes run to run, and so would the file.
    seen: set[frozenset] = set()
    battles: list[tuple[str, str, float, str]] = []
    for d in sorted(cohort):
        n = W[d].nearest
        if not n:
            continue
        rival, gap, rk, _ahead = n
        key = frozenset((d, rival))
        if gap <= 3000 and key not in seen:
            seen.add(key)
            battles.append((d, rival, gap, rk))
    battles.sort(key=lambda b: b[2])
    battles = battles[:5]

    # places gained from the grid mean nothing on a reverse grid (see the cards)
    movers = [] if reverse_grid else sorted(
        ((d, W[d].net_gain) for d in sorted(cohort) if W[d].net_gain and W[d].net_gain > 0),
        key=lambda x: -x[1])[:5]
    passers = sorted(((d, W[d].overtakes) for d in sorted(cohort) if W[d].overtakes >= 3),
                     key=lambda x: -x[1])[:5]

    lines = [f"# {sid} · {venue} · {date} — Midfield briefing", "",
             "Stories from outside the front three. Ready hooks for pundits.",
             "_On-track results; official standings and penalties may differ._", ""]
    for n in notes:
        lines.extend([f"_{n}_", ""])

    def section(head: str, items: list, fmt) -> None:
        if not items:
            return
        lines.append(f"## {head}")
        lines.extend(fmt(it) for it in items)
        lines.append("")

    section("Closest battles", battles,
            lambda b: f"- {b[0]} vs {b[1]}: {_fmt_gap(b[2])} at the flag (race {b[3]}).")
    section("Biggest climbers", movers, lambda m: f"- {m[0]}: +{m[1]} places on the weekend.")
    section("Most passes", passers, lambda p: f"- {p[0]}: {p[1]} on-track passes.")
    section("Milestones", firsts, lambda f: f"- {f[0]}: {f[1].text}")
    return "\n".join(lines) + "\n"


# --------------------------------------------------------------------------- #
# Entry point
# --------------------------------------------------------------------------- #

def _apply_official(W: dict[str, Weekend], record: "career.Career") -> None:
    """The round is in the official export: finishes (and so wins, podiums,
    season bests and the pack) come from it, stewards' decisions included.
    The on-track order said Walnut was P3 at S25 Heartlake; officially he was
    P5. A driver missing from the official round gets no result lines."""
    for label, ww in W.items():
        starts = record.now.get(label, [])
        # one finish per race: a doubled race (two-race nights score double)
        # is listed twice, but the card tells the night as it was raced
        ww.finish_by_race = list({str(s.race): s.pos for s in starts if s.pos}.items())
        ww.finishes = [p for _, p in ww.finish_by_race]
        ww.field_by_race = {str(s.race): record.finishers(s.race, label) for s in starts if s.pos}
        ww.best_finish = min(ww.finishes) if ww.finishes else None


def _pick_event(seasons: dict[str, dict], season: Optional[str],
                round_no: Optional[int]) -> tuple[str, dict]:
    if season is None:
        candidates = [s for s in _ordered_season_ids(seasons) if seasons[s].get("events")]
        if not candidates:
            raise ValueError("no seasons with events in the dataset")
        season = candidates[-1]
    if season not in seasons:
        raise ValueError(f"season {season} not found in dataset")
    events = seasons[season].get("events") or []
    if not events:
        raise ValueError(f"season {season} has no events")
    if round_no is None:
        event = max(events, key=lambda e: e.get("venueOrder", 0))
    else:
        event = next((e for e in events if e.get("venueOrder") == round_no), None)
        if event is None:
            raise ValueError(f"{season} has no round {round_no}")
    return season, event


def list_rounds(dataset_dir: Path, season: Optional[str] = None) -> tuple[str, list[int]]:
    """Resolve the season (default: the latest with races) and its round numbers."""
    seasons = _load_seasons(dataset_dir)
    if not seasons:
        raise ValueError(f"no season files under {dataset_dir / 'seasons'}")
    sid, _ = _pick_event(seasons, season, None)
    events = seasons[sid].get("events") or []
    return sid, sorted(e.get("venueOrder", 0) for e in events)


def generate(dataset_dir: Path, out_dir: Path, *, season: Optional[str] = None,
             round_no: Optional[int] = None, only_driver: Optional[str] = None,
             midfield_only: bool = False,
             reverse_grid_seasons: Iterable[str] = (),
             official_rows: Optional[list] = None,
             official_note: str = "",
             known_names: Optional[Iterable[str]] = None,
             short: bool = False,
             races_per_round: Optional[dict[str, int]] = None) -> dict[str, Any]:
    """Build recap cards for one venue weekend. Returns a small summary dict.

    `official_rows` are the league's official per-race results
    (career.load_official). Without them, career milestones are skipped and
    `official_note` says why. `known_names` are the league names config.json
    maps drivers to: anyone else is an unmapped Steam name whose history can't
    be matched, so they get no career facts (no false "debut"). `short` keeps
    each card to its top SHORT_LINES lines. `races_per_round` (season -> races
    per night, from the official season list) spots a missing result file."""
    seasons = _load_seasons(dataset_dir)
    if not seasons:
        raise ValueError(f"no season files under {dataset_dir / 'seasons'}")
    sid, event = _pick_event(seasons, season, round_no)
    venue = event.get("venue", "Round")
    date = event.get("date", "")
    target_vo = event.get("venueOrder", 0)
    reverse_grid = sid in set(reverse_grid_seasons)
    split = _is_split(seasons[sid])

    hist = _build_history(seasons)
    strength = _driver_strength(hist)
    W = _aggregate_weekend(event, split)
    cohort = _cohort(W)
    field_size = len(W)
    n_races = len(event.get("races") or {})

    record = career.build(official_rows, seasons, sid, target_vo) if official_rows is not None else None
    notes = (list(record.notes) if record
             else [f"Career milestones skipped: {official_note or 'no official results loaded'}."])
    known = set(known_names) if known_names is not None else None
    unmapped = sorted(d for d in W if d not in known) if record and known is not None else []
    if unmapped:
        notes.append(f"No career facts for {', '.join(unmapped)}: not in driverNames, so "
                     "their history can't be matched (run `race-processor roster`).")
    official_now = record is not None and not record.now_provisional
    if official_now:
        _apply_official(W, record)
        cohort = _cohort(W)
        absent = sorted(d for d in W if d not in record.now and d not in unmapped)
        if absent:
            notes.append(f"Not in the official results for this round: {', '.join(absent)}. "
                         "Check who drove (a shared Steam account?); they get no result lines.")
    # A missing result file: the night had more races than the dataset holds.
    # Once the round is exported, its own race count is the truth (a two-race
    # night is two races, whatever the season's usual count); before that, the
    # season's count is all there is.
    if official_now:
        expected = max((s.race for ss in record.now.values() for s in ss), default=0)
    else:
        expected = (races_per_round or {}).get(sid, 0)
    complete = n_races >= expected
    if not complete:
        notes.append(f"The dataset has {n_races} of this night's {expected} races (a result file "
                     "is missing): race numbers on the cards follow the saved files, so check "
                     "them; lap totals are left out.")
        n_races = expected
    pace = _season_pace(seasons[sid], target_vo)
    event_classes = {d: m["class"] for _, race in _races_in_order(event)
                     for d, m in (race.get("drivers") or {}).items() if (m or {}).get("class")}
    # League notes on this night's races (config raceNotes, carried by the
    # dataset): first among the round's notes, on the midfield briefing, and
    # on the card of each driver a note names.
    league_notes: list[str] = []
    card_notes: dict[str, list[str]] = {}
    for rk, race in _races_in_order(event):
        for n in race.get("notes") or []:
            line = f"Race {rk}: {n.get('text', '')}"
            league_notes.append(line)
            for d in n.get("drivers") or []:
                card_notes.setdefault(d, []).append(line)
    notes = league_notes + notes

    out_root = out_dir / sid / _slug(venue)
    out_root.mkdir(parents=True, exist_ok=True)

    everyone: list[tuple[str, Anecdote, list[Anecdote]]] = []
    firsts: list[tuple[str, Anecdote]] = []
    milestones: list[tuple[str, Anecdote]] = []
    summary_rows: list[tuple[str, str]] = []

    drivers = sorted(W, key=lambda d: (W[d].best_finish or 99, d))
    for label in drivers:
        if only_driver and label.lower() != only_driver.lower():
            continue
        ww = W[label]
        extra = ([Anecdote(*f) for f in career.facts_for(label, record)]
                 if record and label not in unmapped else [])
        pace_line = _pace_fact(pace.get(label), target_vo, event_classes.get(label))
        if pace_line:
            extra.append(pace_line)
        anecdotes = build_anecdotes(label, ww, hist.get(label, []), strength, W, cohort,
                                    sid, target_vo, venue, field_size, reverse_grid,
                                    extra=extra,
                                    season_effs=record.season_finishes(label) if record else None,
                                    n_races=n_races, complete=complete)
        headline, supports, more = _rank(anecdotes)
        if headline is None:
            continue
        for a in sorted(anecdotes, key=lambda a: a.impact, reverse=True):
            if a.kind in career.MILESTONE_KINDS:
                milestones.append((label, a))
                firsts.append((label, a))
            elif a.kind == "season_best":
                firsts.append((label, a))
        if not midfield_only:
            (out_root / f"{_slug(label)}.md").write_text(
                _render_card(label, sid, venue, date, headline, supports, more,
                             limit=SHORT_LINES if short else None,
                             notes=card_notes.get(label, ())), encoding="utf-8")
        everyone.append((label, headline, supports))
        summary_rows.append((label, headline.text))

    battles = sorted((b for ww in W.values() for b in ww.battles),
                     key=lambda b: (int(b.race_key) if b.race_key.isdigit() else 999,
                                    b.first_lap, b.driver, b.rival))
    if not midfield_only and not only_driver:
        (out_root / "_everyone.md").write_text(
            _render_everyone(sid, venue, date, everyone, milestones, notes, battles), encoding="utf-8")
    if not only_driver:
        (out_root / "_midfield.md").write_text(
            _render_midfield(sid, venue, date, W, cohort, firsts, reverse_grid,
                             notes=league_notes), encoding="utf-8")

    return {"season": sid, "venue": venue, "date": date, "out": out_root,
            "drivers": len(everyone), "summary": summary_rows,
            "milestones": len(milestones), "battles": len(battles), "notes": notes}
