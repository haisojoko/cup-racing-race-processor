"""Career history and milestones for the recap, from the league's OFFICIAL record.

Why a second source: the dataset is built from saved AC result files, and every
past season is missing some (S18a has 6 of 16 races), so it can't say whether a
podium is someone's first. It once called Chris's win a "career first" when he
already had four. The official record is the markdown export of the Google
Sheet (cup-racing-insights/data/Cup_Racing_Complete_Data.md): every race since
S1, with the stewards' rulings, read through the insights parser (stdlib only).

Rules:

- Career facts (firsts, Nth start/win/podium, career-best, welcome back,
  head-to-head firsts, the season head-to-head with a nearby rival) come only
  from the official record. When it can't be found they are skipped, never
  guessed from the incomplete dataset.
- The round being recapped is usually not in the export yet: the Sheet is
  updated after race night. Its results then come from the on-track data and
  are flagged provisional, so J can check them against any penalties.
- Any earlier round missing from the export is filled from the on-track data
  the same way, with a note saying so.
- The two sources join on (season, venue order) and driver name, never on venue
  text: the dataset's venue names carry AC mod prefixes the Sheet doesn't.
"""

from __future__ import annotations

import importlib.util
import re
import sys
from collections import defaultdict
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Iterable, NamedTuple, Optional

OFFICIAL_MARKDOWN = Path("data") / "Cup_Racing_Complete_Data.md"
OFFICIAL_PARSER = Path("cup_racing_insights") / "parser.py"

_SEASON_RE = re.compile(r"^S(\d+)([a-z]?)$", re.IGNORECASE)


def season_key(name: str) -> tuple[int, str]:
    m = _SEASON_RE.match(name)
    return (int(m.group(1)), m.group(2).lower()) if m else (9999, name)


def ordinal(n: int) -> str:
    suffix = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def flag_takers(race: dict) -> set[str]:
    """Drivers who took the chequered flag, by on-track data: they completed
    the leader's laps, or their last lap ended after the leader finished (a
    lapped car). A car whose last lap ended BEFORE the leader finished, and
    that didn't start another, stopped: it retired, wherever the result file
    ranks it. Result files list retirements too, ranked by laps, so without
    this a car that stopped on lap 1 sat 'on the podium' of a three-car class
    (S24a, Green Kyle), and a 5-of-6-laps retirement read as a podium (S24a
    Fuji, Alfred)."""
    laps = race.get("laps") or {}
    result = [e for e in race.get("result") or [] if e.get("driver")]
    if not result:
        return set()

    def last_crossing(e: dict) -> int:
        t = laps.get(e["driver"])
        return sum(t) if t else (e.get("totalTimeMs") or 0)

    lead_laps = max(e.get("laps") or 0 for e in result)
    lead_time = min(last_crossing(e) for e in result if (e.get("laps") or 0) == lead_laps)
    return {e["driver"] for e in result
            if (e.get("laps") or 0) >= lead_laps or last_crossing(e) >= lead_time}


class Fact(NamedTuple):
    kind: str
    category: str
    impact: float
    text: str


# Kinds J should see at a glance in _everyone.md (and that pundits can use).
MILESTONE_KINDS = frozenset({
    "first_win", "first_podium", "first_top5", "first_top10", "debut", "career_best",
    "win_since", "podium_since", "best_since", "nth_win", "nth_podium", "nth_start",
    "nth_season", "first_pole", "first_fl", "welcome_back", "h2h_first", "attendance",
})

# Facts that already announce this round's win / podium, so the plain weekend
# "Race win" / "Podium" line would just repeat them.
ANNOUNCES_WIN = frozenset({"first_win", "win_since"})
ANNOUNCES_PODIUM = frozenset({"first_podium", "podium_since"})


# --------------------------------------------------------------------------- #
# Loading the official record
# --------------------------------------------------------------------------- #

_PARSED: dict[Path, tuple[Any, str]] = {}


def _parse_official(insights_dir: Optional[Path]) -> tuple[Any, str]:
    """The parsed official export (cached), or (None, reason)."""
    if insights_dir is None:
        return None, "no insightsDir set in config.json"
    if insights_dir in _PARSED:
        return _PARSED[insights_dir]
    md, parser_py = insights_dir / OFFICIAL_MARKDOWN, insights_dir / OFFICIAL_PARSER
    if not md.is_file() or not parser_py.is_file():
        return None, f"official results not found under {insights_dir}"
    name = "_recap_official_parser"
    spec = importlib.util.spec_from_file_location(name, parser_py)
    if spec is None or spec.loader is None:
        return None, f"could not load {parser_py}"
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module      # dataclasses looks its module up here
    try:
        spec.loader.exec_module(module)
        parsed = module.parse_markdown(md)
    except Exception as exc:        # a bad export must never stop the weekly recap
        return None, f"could not read {md.name} ({exc})"
    _PARSED[insights_dir] = (parsed, str(md))
    return _PARSED[insights_dir]


def load_official(insights_dir: Optional[Path]) -> tuple[Optional[list], str]:
    """Official per-race rows, or (None, reason) when they can't be read.

    Loads the insights parser straight from its file, so race-processor needs
    no install step and keeps zero dependencies; a missing sibling repo (e.g. on
    the Windows host) just turns career milestones off."""
    parsed, note = _parse_official(insights_dir)
    return (parsed.race_results if parsed is not None else None), note


def races_per_round(insights_dir: Optional[Path]) -> dict[str, int]:
    """Season -> races per race night, from the official season list. Tells
    the recap when the dataset is missing a race file for the night."""
    parsed, _ = _parse_official(insights_dir)
    if parsed is None:
        return {}
    return {s.season_id: s.races_per_venue for s in getattr(parsed, "seasons", []) or []
            if getattr(s, "races_per_venue", 0)}


# --------------------------------------------------------------------------- #
# The career index
# --------------------------------------------------------------------------- #

@dataclass(frozen=True)
class Start:
    """One driver's start in one race. DNS rows are never stored."""
    season: str
    venue_order: int
    race: int
    pos: Optional[int]           # classified finish; None for DNF/DSQ/NC
    pole: bool = False
    fl: bool = False
    provisional: bool = False    # from on-track data, not the official record
    laps: Optional[int] = None   # laps completed (on-track data only)
    finished: Optional[bool] = None   # took the flag (on-track data); None = unknown


def _chrono(s: Start) -> tuple:
    return (season_key(s.season), s.venue_order, s.race)


@dataclass
class Career:
    sid: str
    target_vo: int
    before: dict[str, list[Start]]       # every start before the recapped round, in order
    now: dict[str, list[Start]]          # the recapped round
    nights: list[tuple[str, int]]        # every race night up to and including this one
    seasons: list[str]                   # every season up to and including this one
    split: bool                          # this season awards its titles per class
    split_seasons: frozenset[str]
    now_provisional: bool
    notes: list[str] = field(default_factory=list)
    classes: dict[str, str] = field(default_factory=dict)   # driver -> class tonight, split seasons only
    # split season -> driver -> class (the dataset's season class block), to tell
    # whether two drivers were racing each other in a class-split race
    season_classes: dict[str, dict[str, str]] = field(default_factory=dict)
    _finish_maps: dict[str, dict[tuple, int]] = field(default_factory=dict, repr=False)
    _strength: dict[str, float] = field(default_factory=dict, repr=False)

    def class_tag(self, label: str) -> str:
        """' (GT3 class)' on a split season, where every finish is a class finish."""
        cls = self.classes.get(label) if self.split else None
        return f" ({cls} class)" if cls else ""

    def season_finishes(self, label: str) -> list[int]:
        """Classified finishes earlier this season (for season-best)."""
        return [s.pos for s in self.before.get(label, []) if s.season == self.sid and s.pos]

    def finish_map(self, label: str) -> dict[tuple, int]:
        """(season, venue, race) -> classified finish, before this round."""
        if label not in self._finish_maps:
            self._finish_maps[label] = {
                (s.season, s.venue_order, s.race): s.pos for s in self.before.get(label, []) if s.pos}
        return self._finish_maps[label]

    def finishers(self, race: int, label: str) -> int:
        """How many classified finishers `label`'s group (class on a split
        season) had in a race tonight: a podium in a three-car class is just
        finishing."""
        mine = self.classes.get(label) if self.split else None
        # count drivers, not entries: a doubled race lists each driver twice
        return sum(1 for d, starts in self.now.items()
                   if any(s.race == race and s.pos for s in starts)
                   and (not self.split or self.classes.get(d) == mine))

    def comparable(self, a: str, b: str) -> Optional[list[tuple[int, int]]]:
        """(a's finish, b's finish) in every earlier race both finished while
        racing each other: any race of a single-class or combined season, and
        same-class races of a split season (class positions of two classes
        don't compare). None when a shared split-season race can't be judged
        because a class is unknown: no head-to-head claim is safe then."""
        theirs = self.finish_map(b)
        out: list[tuple[int, int]] = []
        for key, p in self.finish_map(a).items():
            q = theirs.get(key)
            if q is None:
                continue
            if key[0] in self.split_seasons:
                block = self.season_classes.get(key[0], {})
                if block.get(a) is None or block.get(b) is None:
                    return None
                if block[a] != block[b]:
                    continue
            out.append((p, q))
        return out

    def strength(self, label: str) -> float:
        """Mean official finish before this round; lower = stronger."""
        if label not in self._strength:
            fins = [s.pos for s in self.before.get(label, []) if s.pos]
            self._strength[label] = sum(fins) / len(fins) if fins else 99.0
        return self._strength[label]


def _on_track(event: dict, sid: str, split: bool) -> dict[str, list[Start]]:
    """A dataset event as provisional starts (class position on split seasons).
    A car that didn't take the flag (flag_takers) gets no position, like a DNF in
    the official record: it's still a start, never a finish to celebrate."""
    out: dict[str, list[Start]] = defaultdict(list)
    vo = event.get("venueOrder", 0)
    races = sorted((event.get("races") or {}).items(),
                   key=lambda kv: int(kv[0]) if str(kv[0]).isdigit() else 999)
    for rk, race in races:
        took_flag = flag_takers(race)
        for e in race.get("result") or []:
            label = e.get("driver")
            if not label:
                continue
            pos = e.get("position")
            if split and e.get("classPosition") is not None:
                pos = e["classPosition"]
            if label not in took_flag:
                pos = None
            out[label].append(Start(sid, vo, int(rk) if str(rk).isdigit() else 0, pos,
                                    provisional=True, laps=e.get("laps"),
                                    finished=label in took_flag))
    return dict(out)


def _entered_twice(now: dict[str, list[Start]]) -> bool:
    """Every driver's official races come in identical pairs (R1 = R2, R3 = R4,
    ...): a two-race night entered twice so it scores double (see build)."""
    for starts in now.values():
        by_race = {s.race: s.pos for s in starts}
        for r, pos in by_race.items():
            twin = r + 1 if r % 2 else r - 1
            if twin not in by_race or by_race[twin] != pos:
                return False
    return bool(now)


def build(official_rows: Iterable[Any], seasons: dict[str, dict],
          sid: str, target_vo: int) -> Career:
    """Index official results around one target round, filling gaps from the
    on-track dataset (see module notes)."""
    split_seasons = frozenset(
        s for s, d in seasons.items()
        if ((d.get("classes") or {}).get("championship") == "split"))
    tkey = season_key(sid)

    def is_before(season: str, vo: int) -> bool:
        k = season_key(season)
        return k < tkey or (k == tkey and vo < target_vo)

    before: dict[str, list[Start]] = defaultdict(list)
    now: dict[str, list[Start]] = defaultdict(list)
    nights: set[tuple[str, int]] = set()
    now_races: set[int] = set()
    for r in official_rows:
        if r.dns:
            continue
        night = (r.season_id, r.venue_order)
        st = Start(r.season_id, r.venue_order, r.race_num,
                   None if getattr(r, "dnf", False) else r.position,
                   bool(r.is_pole), bool(r.is_fastest_lap))
        if is_before(*night):
            before[r.driver].append(st)
            nights.add(night)
        elif night == (sid, target_vo):
            now[r.driver].append(st)
            now_races.add(r.race_num)

    notes: list[str] = []
    filled: list[str] = []
    for season_id, sdata in seasons.items():
        for ev in sdata.get("events") or []:
            vo = ev.get("venueOrder", 0)
            if is_before(season_id, vo) and (season_id, vo) not in nights:
                for label, starts in _on_track(ev, season_id, season_id in split_seasons).items():
                    before[label].extend(starts)
                nights.add((season_id, vo))
                filled.append(f"{season_id} round {vo}")
    if filled:
        filled.sort(key=lambda t: (season_key(t.split()[0]), int(t.split()[-1])))
        notes.append("Not in the official export yet, so career counts use on-track "
                     "results for: " + ", ".join(filled) + ".")

    event = next((ev for ev in (seasons.get(sid) or {}).get("events") or []
                  if ev.get("venueOrder") == target_vo), {})
    # League rule: a two-race night runs each race (and qualifying) at double
    # length and enters it twice in the official results, so it scores double:
    # R1 = R2 is the first race, R3 = R4 the second. Map the copies onto the
    # real races; both still count (starts, wins, podiums) in career totals,
    # as the league intends.
    n_files = len(event.get("races") or {})
    if now and n_files and len(now_races) == 2 * n_files and _entered_twice(now):
        now = defaultdict(list, {d: [replace(s, race=(s.race + 1) // 2) for s in ss]
                                 for d, ss in now.items()})
        now_races = {(r + 1) // 2 for r in now_races}
    if now and len(now_races) >= len(event.get("races") or {}):
        provisional = False
        # The export has no lap counts. When the saved race files line up with
        # the official races, take who took the flag from them, so a rival who
        # retired still doesn't count as "beaten" (_beat_on_the_road).
        if len(now_races) == len(event.get("races") or {}):
            track = {(d, s.race): s for d, ss in _on_track(event, sid, sid in split_seasons).items()
                     for s in ss}
            now = defaultdict(list, {
                d: [replace(s, laps=track[(d, s.race)].laps, finished=track[(d, s.race)].finished)
                    if (d, s.race) in track else s for s in ss]
                for d, ss in now.items()})
    else:
        now = defaultdict(list, _on_track(event, sid, sid in split_seasons))
        provisional = True
        notes.append(f"{sid} round {target_vo} is not in the official export yet: milestones "
                     "use on-track results. Check them against any penalties before sending.")
    nights.add((sid, target_vo))

    classes: dict[str, str] = {}
    if sid in split_seasons:
        for race in (event.get("races") or {}).values():
            for d, meta in (race.get("drivers") or {}).items():
                if (meta or {}).get("class"):
                    classes[d] = meta["class"]
    season_classes = {s: dict(((seasons.get(s) or {}).get("classes") or {}).get("drivers") or {})
                      for s in split_seasons}

    for starts in before.values():
        starts.sort(key=_chrono)
    ordered_nights = sorted(nights, key=lambda n: (season_key(n[0]), n[1]))
    return Career(sid=sid, target_vo=target_vo, before=dict(before), now=dict(now),
                  nights=ordered_nights,
                  seasons=sorted({n[0] for n in ordered_nights}, key=season_key),
                  split=sid in split_seasons, split_seasons=split_seasons,
                  now_provisional=provisional, notes=notes, classes=classes,
                  season_classes=season_classes)


# --------------------------------------------------------------------------- #
# Milestone ladders
# --------------------------------------------------------------------------- #

def _start_milestone(n: int) -> bool:
    return n in (25, 50, 75) or (n >= 100 and n % 50 == 0)


def _win_milestone(n: int) -> bool:
    return n in (5, 10, 15, 20) or (n >= 25 and n % 25 == 0)


def _podium_milestone(n: int) -> bool:
    return n in (5, 10) or (n >= 25 and n % 25 == 0)


def _streak_milestone(n: int) -> bool:
    return n in (5, 10, 15, 20, 25) or (n >= 30 and n % 10 == 0)


def _reached(count_before: int, now: list[Start], counts, is_milestone) -> Optional[tuple[int, int]]:
    """Highest milestone the running count hit this round: (milestone, race)."""
    n, hit = count_before, None
    for s in now:
        if counts(s):
            n += 1
            if is_milestone(n):
                hit = (n, s.race)
    return hit


# --------------------------------------------------------------------------- #
# Facts
# --------------------------------------------------------------------------- #

# A result only counts as one when it beat someone: a win needs a rival, a
# podium a fourth car, a top 5 a sixth, a top 10 an eleventh — in the driver's
# own class on a split season. (S24a's Hypercar class often had three cars.)
_FIELD_FOR = {1: 2, 3: 4, 5: 6, 10: 11}


def _best_tonight(label: str, c: Career, limit: int) -> Optional[tuple[int, int]]:
    """(position, race) of tonight's best finish inside `limit` in a race
    whose field makes that result mean something (see _FIELD_FOR)."""
    need = _FIELD_FOR[limit]
    ok = [(s.pos, s.race) for s in c.now.get(label, [])
          if s.pos and s.pos <= limit and c.finishers(s.race, label) >= need]
    return min(ok) if ok else None


def _finish_firsts(label: str, before: list[Start], c: Career, tag: str) -> list[Fact]:
    """The best career story in this round's results: a first, a career best,
    or the best result in seasons. At most one line."""
    fins = [s.pos for s in before if s.pos]

    def ever(limit: int) -> bool:
        return any(x <= limit for x in fins)

    win = _best_tonight(label, c, 1)
    if win and not ever(1):
        return [Fact("first_win", "milestone", 99, f"First Cup Racing win{tag} — race {win[1]}.")]
    pod = _best_tonight(label, c, 3)
    if pod and not ever(3):
        return [Fact("first_podium", "milestone", 95,
                     f"First Cup Racing podium{tag} — P{pod[0]} in race {pod[1]}.")]
    # Below the podium, class results (split seasons) and overall results don't
    # compare: P4 of a five-car class isn't a "first top 5" next to a career of
    # overall finishes.
    if c.split:
        return []
    top5 = _best_tonight(label, c, 5)
    if top5 and not ever(5):
        return [Fact("first_top5", "milestone", 93,
                     f"First top-5 finish in Cup Racing{tag} — P{top5[0]} in race {top5[1]}.")]
    top10 = _best_tonight(label, c, 10)
    if top10 and not ever(10):
        return [Fact("first_top10", "milestone", 92,
                     f"First top-10 finish in Cup Racing{tag} — P{top10[0]} in race {top10[1]}.")]
    # career best / best in a while: from a finish that beat another finisher
    beat = [(s.pos, s.race) for s in c.now.get(label, [])
            if s.pos and s.pos < c.finishers(s.race, label)]
    if not beat:
        return []
    p, rk = min(beat)
    if fins and p < min(fins):
        return [Fact("career_best", "milestone", 90,
                     f"Career-best finish{tag} — P{p} in race {rk} (previous best P{min(fins)}).")]

    # Best in a long while: the last result this good was two or more seasons
    # back, with real racing in between (not just time away).
    limit = 1 if p == 1 else (3 if p <= 3 else p)
    last = max((i for i, s in enumerate(before) if s.pos and s.pos <= limit), default=None)
    if last is None:
        return []
    then = before[last].season
    seasons_ago = c.seasons.index(c.sid) - c.seasons.index(then)
    starts_since = len(before) - 1 - last
    if seasons_ago < 2 or starts_since < 8:
        return []
    # A win or podium "since" stands in for the card's plain "Race win" (91) or
    # "Podium" (90) line (ANNOUNCES_WIN / ANNOUNCES_PODIUM), so it carries that
    # weight: at 76 it sank a comeback win below "Best result of the season".
    if p == 1:
        return [Fact("win_since", "milestone", 91, f"First win since {then}{tag} — race {rk}.")]
    if p <= 3 and c.finishers(rk, label) >= _FIELD_FOR[3]:
        return [Fact("podium_since", "milestone", 90,
                     f"First podium since {then}{tag} — P{p} in race {rk}.")]
    return [Fact("best_since", "milestone", 76, f"Best finish since {then}{tag} — P{p} in race {rk}.")]


def facts_for(label: str, c: Career) -> list[Fact]:
    """Career milestones for one driver this round (positive-only)."""
    now = c.now.get(label) or []
    if not now:
        return []
    before = c.before.get(label) or []
    finishes = [(s.pos, s.race) for s in now if s.pos]
    best_now = min(finishes) if finishes else None
    tag = c.class_tag(label)
    out: list[Fact] = []

    if not before:
        win, pod = _best_tonight(label, c, 1), _best_tonight(label, c, 3)
        if win:
            out.append(Fact("first_win", "milestone", 99,
                            f"Won on Cup Racing debut{tag} — race {win[1]}."))
        elif pod:
            out.append(Fact("first_podium", "milestone", 95,
                            f"Podium on Cup Racing debut{tag} — P{pod[0]} in race {pod[1]}."))
        else:
            n = len(now)
            tail = f", best finish P{best_now[0]}" if best_now else ""
            out.append(Fact("debut", "milestone", 94,
                            f"Cup Racing debut — {n} {'race' if n == 1 else 'races'} in the books{tail}."))
    else:
        if best_now:
            out.extend(_finish_firsts(label, before, c, tag))
        wins = _reached(sum(1 for s in before if s.pos == 1), now,
                        lambda s: s.pos == 1, _win_milestone)
        if wins:
            out.append(Fact("nth_win", "milestone", 93,
                            f"{ordinal(wins[0])} Cup Racing win{tag} — race {wins[1]}."))
        pods = _reached(sum(1 for s in before if s.pos and s.pos <= 3), now,
                        lambda s: bool(s.pos and s.pos <= 3), _podium_milestone)
        if pods:
            out.append(Fact("nth_podium", "milestone", 90,
                            f"{ordinal(pods[0])} Cup Racing podium{tag} — race {pods[1]}."))
        last = before[-1]
        if c.seasons.index(c.sid) - c.seasons.index(last.season) >= 2:
            out.append(Fact("welcome_back", "relatedness", 85,
                            f"Back on the grid — first race since {last.season}."))
        if not any(s.season == c.sid for s in before):
            n_seasons = len({s.season for s in before} | {c.sid})
            if n_seasons % 5 == 0:
                out.append(Fact("nth_season", "milestone", 84,
                                f"{ordinal(n_seasons)} Cup Racing season under way."))

    starts = _reached(len(before), now, lambda s: True, _start_milestone)
    if starts:
        out.append(Fact("nth_start", "milestone", 86,
                        f"{ordinal(starts[0])} Cup Racing start — race {starts[1]}."))
    else:
        # something to come back for: a start milestone the next race night reaches
        done, per_night = len(before) + len(now), len({s.race for s in now})
        nxt = next((m for m in range(done + 1, done + per_night + 1) if _start_milestone(m)), None)
        if nxt:
            out.append(Fact("next_start", "floor", 20,
                            f"A {ordinal(nxt)} Cup Racing start is one race night away."))

    # poles and fastest laps are league awards: only claimed from the official record
    if not c.now_provisional:
        pole = next((s.race for s in now if s.pole), None)
        if pole and not any(s.pole for s in before):
            out.append(Fact("first_pole", "milestone", 88, f"First Cup Racing pole — race {pole}."))
        fl = next((s.race for s in now if s.fl), None)
        if fl and not any(s.fl for s in before):
            out.append(Fact("first_fl", "milestone", 87, f"First Cup Racing fastest lap — race {fl}."))

    attended = {(s.season, s.venue_order) for s in before} | {(c.sid, c.target_vo)}
    streak = 0
    for night in reversed(c.nights):
        if night not in attended:
            break
        streak += 1
    if _streak_milestone(streak):
        out.append(Fact("attendance", "relatedness", 60, f"{streak} race nights in a row."))

    h2h = _first_time_ahead(label, c)
    if h2h:
        out.append(h2h[0])
    rivalry = _season_h2h(label, c, skip=frozenset({h2h[1]}) if h2h else frozenset())
    if rivalry:
        out.append(rivalry)
    night = _best_night(label, c)
    if night:
        out.append(night)
    return out


def _beat_on_the_road(mine: Start, theirs: Start) -> bool:
    """Finished ahead with the rival still running: finishing ahead of a car
    that retired isn't a story to tell them."""
    if not (mine.pos and theirs.pos and mine.pos < theirs.pos):
        return False
    if theirs.finished is False:
        return False
    return mine.laps is None or theirs.laps is None or theirs.laps >= mine.laps


def _first_time_ahead(label: str, c: Career, min_shared: int = 5) -> Optional[tuple[Fact, str]]:
    """Finished ahead of someone for the first time, after at least `min_shared`
    races together. If several, the strongest such rival. Returns the fact and
    the rival's name.

    "Races together" are the ones where they were racing each other
    (Career.comparable): on a split season only same-class races count, and a
    split-season race with an unknown class rules the claim out."""
    if c.split:
        return None
    mine_now = {s.race: s for s in c.now.get(label, []) if s.pos}
    best: Optional[tuple[float, str, int, int]] = None
    for other, starts in c.now.items():
        if other == label:
            continue
        theirs_now = {s.race: s for s in starts if s.pos}
        races = [r for r in sorted(mine_now)
                 if r in theirs_now and _beat_on_the_road(mine_now[r], theirs_now[r])]
        if not races:
            continue
        shared = c.comparable(label, other)
        if shared is None or len(shared) < min_shared or any(m < t for m, t in shared):
            continue
        cand = (c.strength(other), other, races[0], len(shared))
        if best is None or cand[:2] < best[:2]:
            best = cand
    if best is None:
        return None
    _, other, rk, n = best
    return (Fact("h2h_first", "relatedness", 80,
                 f"Finished ahead of {other} for the first time (race {rk}), after {n} races together."),
            other)


RIVALS_CONSIDERED = 3   # how many nearby drivers a season head-to-head looks at


def _season_h2h(label: str, c: Career, skip: frozenset[str] = frozenset(),
                min_shared: int = 6) -> Optional[Fact]:
    """This season's head-to-head with a nearby rival.

    Drivers are put in order of average finish this season, and the rivals
    considered are the RIVALS_CONSIDERED nearest in that order on EITHER side:
    the leader looks down, the last driver looks up, so nobody runs out of
    rivals at the edge of the order. A rival must have raced tonight (so the
    tally just moved), in the same class on a split season, with 6+ races both
    finished across 2+ race nights.

    Shown for the nearest rival the driver leads, or is level with when the
    rival has the stronger career record. Never when the driver trails."""
    def season_fins(d: str) -> dict[tuple[int, int], int]:
        return {(s.venue_order, s.race): s.pos
                for s in (*c.before.get(d, ()), *c.now.get(d, ())) if s.season == c.sid and s.pos}

    if c.split and label not in c.classes:
        return None
    mine = season_fins(label)
    pool: dict[str, tuple[dict, list]] = {}
    for other in c.now:
        if other == label or other in skip:
            continue
        if c.split and c.classes.get(other) != c.classes[label]:
            continue
        theirs = season_fins(other)
        shared = [k for k in mine if k in theirs]
        if len(shared) >= min_shared and len({vo for vo, _ in shared}) >= 2:
            pool[other] = (theirs, shared)
    if not pool:
        return None

    def avg(fins: dict) -> float:
        return sum(fins.values()) / len(fins)

    order = sorted([label, *pool], key=lambda d: (avg(mine if d == label else pool[d][0]), d))
    rank = {d: i for i, d in enumerate(order)}
    nearest = sorted(pool, key=lambda d: (abs(rank[d] - rank[label]), rank[d]))[:RIVALS_CONSIDERED]
    for other in nearest:
        theirs, shared = pool[other]
        ahead = sum(1 for k in shared if mine[k] < theirs[k])
        behind = sum(1 for k in shared if mine[k] > theirs[k])
        if ahead > behind:
            return Fact("season_h2h", "relatedness", 58,
                        f"Ahead of {other} in {ahead} of {len(shared)} races together this season.")
        if ahead == behind and ahead and c.strength(other) < c.strength(label):
            return Fact("season_h2h", "relatedness", 58,
                        f"Level with {other} this season — ahead in {ahead} of "
                        f"{len(shared)} races together.")
    return None


def _best_night(label: str, c: Career) -> Optional[Fact]:
    """Best average finish of any race night this season. Only full nights
    compare, tonight and before: every race of the night started and finished.
    An average over two of four races, or one that leaves a retirement out,
    would flatter (S25 Heartlake: 4.5 from two races beat full nights)."""
    night_races: dict[int, int] = defaultdict(int)
    for starts in c.before.values():
        for s in starts:
            if s.season == c.sid:
                night_races[s.venue_order] = max(night_races[s.venue_order], s.race)
    earlier: dict[int, list[int]] = defaultdict(list)
    for s in c.before.get(label, []):
        if s.season == c.sid and s.pos:
            earlier[s.venue_order].append(s.pos)
    earlier = {vo: p for vo, p in earlier.items() if len(p) >= 2 and len(p) == night_races[vo]}
    tonight = max((s.race for starts in c.now.values() for s in starts), default=0)
    # one finish per race: a doubled race (two-race nights) is listed twice
    now = list({s.race: s.pos for s in c.now.get(label, []) if s.pos}.values())
    if not earlier or len(now) < 2 or len(now) != tonight:
        return None
    avg = sum(now) / len(now)
    if avg < min(sum(p) / len(p) for p in earlier.values()) - 0.05:
        return Fact("best_night", "progress", 70,
                    f"Best race night of {c.sid} so far — average finish {avg:.1f}.")
    return None
