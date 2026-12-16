"""Tests for the post-round recap card generator."""

import json
from types import SimpleNamespace

from race_processor import recap


def _race(order_times: list[tuple[str, int]], laps: int = 10) -> dict:
    """A race from (driver, totalTimeMs) pairs in finishing order. Lap times are
    even splits of the total, so the gaps at each crossing are realistic."""
    result, grid, laps_map, drivers = [], [], {}, {}
    for pos, (label, total) in enumerate(order_times, 1):
        result.append({"driver": label, "driverKey": label, "position": pos,
                       "totalTimeMs": total, "laps": laps, "bestLapMs": 60_000})
        grid.append(label)
        each = total // laps
        laps_map[label] = [each + total - each * laps] + [each] * (laps - 1)
        drivers[label] = {"driver": label, "car": "F1"}
    return {"grid": grid, "gridConfidence": "high", "positionChanges": None,
            "drivers": drivers, "result": result, "overtakes": [], "contacts": [],
            "cuts": {}, "laps": laps_map}


def _season() -> dict:
    # Alpha wins both races (a sweep). Bravo holds Charlie off by 0.059s in race 2.
    r1 = _race([("Alpha", 100_000), ("Bravo", 105_000), ("Charlie", 106_000)])
    r2 = _race([("Alpha", 100_000), ("Bravo", 105_000), ("Charlie", 105_059)])
    return {"schemaVersion": 2, "season": "S23", "events": [
        {"eventId": "e1", "venue": "Testville", "venueOrder": 1,
         "date": "2026-01-01", "races": {"1": r1, "2": r2}}]}


def _write_dataset(tmp_path, season_data, sid="S23"):
    (tmp_path / "seasons").mkdir(parents=True, exist_ok=True)
    (tmp_path / "seasons" / f"{sid}.json").write_text(
        json.dumps(season_data), encoding="utf-8")
    return tmp_path


def test_generate_writes_a_card_per_driver(tmp_path):
    ds = _write_dataset(tmp_path, _season())
    out = tmp_path / "out"
    info = recap.generate(ds, out, season="S23")

    assert info["drivers"] == 3
    folder = out / "S23" / "testville"
    assert (folder / "_everyone.md").exists()
    assert (folder / "_midfield.md").exists()
    for driver in ("alpha", "bravo", "charlie"):
        assert (folder / f"{driver}.md").exists()


def test_winner_headlines_the_sweep_not_places_gained(tmp_path):
    ds = _write_dataset(tmp_path, _season())
    out = tmp_path / "out"
    recap.generate(ds, out, season="S23")
    assert "Clean sweep" in (out / "S23" / "testville" / "alpha.md").read_text()


def test_win_leads_the_card_even_with_a_huge_pass_count(tmp_path):
    season = _season()
    season["events"][0]["races"]["1"]["overtakes"] = [{"lap": 2, "driver": "Alpha", "passed": "Bravo"}] * 40
    ds = _write_dataset(tmp_path, season)
    out = tmp_path / "out"
    recap.generate(ds, out, season="S23")
    bullets = [l for l in (out / "S23" / "testville" / "alpha.md").read_text().splitlines()
               if l.startswith("- ")]
    assert bullets[0].startswith("- Clean sweep")
    assert any("40 on-track passes" in b for b in bullets)


def test_found_time_reports_the_fastest_later_lap_not_the_last_race(tmp_path):
    # Charlie's race 2 is his fastest; race 3 is slower than race 1 (e.g. stuck in
    # reverse-grid traffic). The gain is race 1 -> race 2, and it must still show.
    season = _season()
    races = season["events"][0]["races"]
    races["3"] = _race([("Alpha", 100_000), ("Bravo", 105_000), ("Charlie", 106_000)])
    for rk, ms in {"1": 61_000, "2": 60_000, "3": 61_500}.items():
        for e in races[rk]["result"]:
            if e["driver"] == "Charlie":
                e["bestLapMs"] = ms
    ds = _write_dataset(tmp_path, season)
    out = tmp_path / "out"
    recap.generate(ds, out, season="S23")
    charlie = (out / "S23" / "testville" / "charlie.md").read_text()
    assert "Found time through the day: best lap 1:01.000 (race 1) → 1:00.000 (race 2)." in charlie


def test_photo_finish_is_direction_aware(tmp_path):
    ds = _write_dataset(tmp_path, _season())
    out = tmp_path / "out"
    recap.generate(ds, out, season="S23")
    folder = out / "S23" / "testville"

    # They were within a second every lap, so each card tells the battle from
    # its own side, with the finish-line gap folded in (one line, not two).
    charlie = (folder / "charlie.md").read_text()            # Charlie lost the scrap
    assert ("Chased Bravo for all 10 laps of race 2 — never more than 0.1s behind, "
            "0.059s at the flag — a photo finish.") in charlie
    assert "Kept Bravo" not in charlie

    bravo = (folder / "bravo.md").read_text()                # Bravo won it — never "behind"
    assert ("Kept Charlie behind for all 10 laps of race 2 — never more than 0.1s apart, "
            "0.059s at the flag — a photo finish.") in bravo
    assert "behind Charlie" not in bravo
    assert "Held off Charlie" not in bravo


def test_every_participant_gets_a_headline(tmp_path):
    """The floor guarantee: nobody is left without a positive line."""
    ds = _write_dataset(tmp_path, _season())
    info = recap.generate(ds, tmp_path / "out", season="S23")
    assert info["summary"]
    assert all(headline.strip() for _, headline in info["summary"])


def _mc_race(rows, laps_by_driver=None):
    """A multi-class race from (driver, class, overall_pos, class_pos, total_ms)."""
    result, drivers, laps_map = [], {}, {}
    for driver, cls, pos, cpos, total in rows:
        result.append({"driver": driver, "driverKey": driver, "position": pos,
                       "classPosition": cpos, "totalTimeMs": total, "laps": 8, "bestLapMs": 60_000})
        drivers[driver] = {"driver": driver, "car": "c", "class": cls}
        laps_map[driver] = (laps_by_driver or {}).get(driver, [60_000] * 8)
    grid = [r[0] for r in sorted(rows, key=lambda r: r[2])]
    return {"grid": grid, "gridConfidence": "high", "positionChanges": None,
            "drivers": drivers, "result": result, "overtakes": [], "contacts": [],
            "cuts": {}, "laps": laps_map}


def _mc_season():
    # Ada sweeps GT3; Bree is the GT3 runner-up in a photo finish; Cid (Street)
    # finishes overall BETWEEN them, to test that "nearest rival" stays in-class.
    rows = [("Ada", "GT3", 1, 1, 100_000),
            ("Cid", "Street", 2, 1, 100_400),
            ("Bree", "GT3", 3, 2, 100_450)]
    varied = {"Cid": [60_000, 66_000, 61_000, 70_000, 60_500, 64_000, 60_000, 63_000]}
    r1 = _mc_race(rows, varied)
    r2 = _mc_race(rows, varied)
    return {"schemaVersion": 2, "season": "S14",
            "classes": {"championship": "split", "order": ["GT3", "Street"]},
            "events": [{"eventId": "e1", "venue": "Testring", "venueOrder": 1,
                        "date": "2026-01-01", "races": {"1": r1, "2": r2}}]}


def test_multiclass_fidelity(tmp_path):
    ds = _write_dataset(tmp_path, _mc_season(), sid="S14")
    out = tmp_path / "out"
    recap.generate(ds, out, season="S14")
    folder = out / "S14" / "testring"

    ada = (folder / "ada.md").read_text()
    assert "GT3" in ada                       # class-aware win text
    assert "Career-first" not in ada          # no fabricated career milestones from incomplete data
    # nearest rival is the same-class car (Bree), not the overall-adjacent Street car (Cid)
    assert "Bree" in ada and "Cid" not in ada

    # consistency is shown for every driver, even a non-metronomic one, as a data line
    assert "Lap consistency:" in (folder / "cid.md").read_text()


def _rich_race(rows):
    """A race carrying positions/sectors/laps so the new stats can fire.

    rows: (driver, finish_pos, positions[list], laps[list], sectors[list[list]]).
    """
    result, grid, laps_map, drivers, positions, sectors = [], [], {}, {}, {}, {}
    for driver, pos, postrace, laps, secs in rows:
        result.append({"driver": driver, "driverKey": driver, "position": pos,
                       "totalTimeMs": sum(laps), "laps": len(laps),
                       "bestLapMs": min(laps)})
        grid.append(driver)
        laps_map[driver] = laps
        positions[driver] = postrace
        sectors[driver] = secs
        drivers[driver] = {"driver": driver, "car": "F1"}
    return {"grid": grid, "gridConfidence": "high", "positionChanges": None,
            "drivers": drivers, "result": result, "overtakes": [], "contacts": [],
            "cuts": {}, "laps": laps_map, "positions": positions, "sectors": sectors}


def _rich_season():
    # Winner up front; Dan is a midfielder (P5) who charges late, sets his best
    # lap on the final lap, strings a tight streak, and owns the pack's fastest
    # lap + Sector 1. Eve and Fay are slower pack cars for the crowns to beat
    # (a crown needs three or more in the pack).
    fast = [80_000, 80_100, 80_050, 80_000, 79_900, 79_800]   # improving, best last
    steady = [80_070, 80_060, 80_050, 80_055, 80_050, 80_040]  # tight streak, best last
    slow = [90_000, 90_500, 90_200, 90_800, 90_100, 90_600]
    slower = [95_000, 95_500, 95_200, 95_800, 95_100, 95_600]
    sec_fast = [[26_000, 27_000, 27_000]] * 6
    sec_slow = [[30_000, 30_000, 30_000]] * 6
    dan = ("Dan", 5, [8, 8, 8, 7, 6, 5], steady, [[26_000, 27_000, 27_000]] * 6)
    r1 = _rich_race([
        ("Win", 1, [1, 1, 1, 1, 1, 1], fast, sec_fast),
        dan,
        ("Eve", 6, [6, 6, 6, 7, 7, 6], slow, sec_slow),
        ("Fay", 7, [7, 7, 7, 8, 8, 7], slower, sec_slow),
    ])
    # Dan's two places in the final third are clean passes (laps 5 and 6)
    r1["overtakes"] = [{"lap": 5, "driver": "Dan", "passed": "Eve", "positionsGained": 1},
                       {"lap": 6, "driver": "Dan", "passed": "Fay", "positionsGained": 1}]
    return {"schemaVersion": 2, "season": "S23", "events": [
        {"eventId": "e1", "venue": "Testville", "venueOrder": 1,
         "date": "2026-01-01", "races": {"1": r1}}]}


def test_new_stats_fire_for_a_midfielder(tmp_path):
    ds = _write_dataset(tmp_path, _rich_season())
    out = tmp_path / "out"
    recap.generate(ds, out, season="S23")
    dan = (out / "S23" / "testville" / "dan.md").read_text()
    assert "Late-race charge" in dan
    assert "Pushing to the flag" in dan
    assert "laps inside" in dan
    assert "Fastest lap of anyone in the midfield" in dan
    assert "Fastest through Sector 1" in dan


# --------------------------------------------------------------------------- #
# Career milestones (official record) and the newer weekend lines
# --------------------------------------------------------------------------- #

def _off(season, vo, race, driver, pos, *, dns=False, pole=False, fl=False):
    """One official result row, shaped like the insights parser's RaceResultRow."""
    return SimpleNamespace(season_id=season, venue_order=vo, race_num=race, driver=driver,
                           position=pos, is_pole=pole, is_fastest_lap=fl, dns=dns, dnf=False)


def _night(season, vo, order, races=4):
    """Official rows for one race night with the same finishing order every race."""
    return [_off(season, vo, r, d, i + 1) for r in range(1, races + 1) for i, d in enumerate(order)]


def _cards(tmp_path, season_data, official):
    ds = _write_dataset(tmp_path, season_data)
    out = tmp_path / "out"
    info = recap.generate(ds, out, season="S23", official_rows=official)
    folder = out / "S23" / "testville"
    return info, (lambda d: (folder / f"{d}.md").read_text()), folder


def test_career_firsts_come_from_the_official_record(tmp_path):
    # S22 exists only in the official record: Alpha already won there and
    # Charlie podiumed; Bravo never has. This weekend Bravo is P2 twice, in a
    # four-car field (in a three-car one a podium is just finishing).
    official = _night("S22", 1, ["Alpha", "Charlie", "Delta", "Bravo"])
    season = _season()
    for race in season["events"][0]["races"].values():
        extra = _race([("Delta", 140_000)])
        race["result"].append({**extra["result"][0], "position": 4})
        race["laps"]["Delta"] = extra["laps"]["Delta"]
        race["drivers"]["Delta"] = extra["drivers"]["Delta"]
        race["grid"].append("Delta")
    info, card, folder = _cards(tmp_path, season, official)
    bravo = card("bravo")
    assert "First Cup Racing podium — P2 in race 1." in bravo
    assert "2 podiums at Testville." in bravo           # the count still adds something
    assert "First Cup Racing win" not in card("alpha")  # the Chris case: no false first
    everyone = (folder / "_everyone.md").read_text()
    assert "- Bravo: First Cup Racing podium — P2 in race 1." in everyone
    assert "not in the official export yet" in everyone  # this round is on-track: provisional


def test_debut_and_round_number_starts(tmp_path):
    # Alpha has 98 official starts (all wins); Bravo, Charlie and Delta have none.
    official = [_off("S22", vo, r, "Alpha", 1) for vo in range(1, 26) for r in range(1, 5)][:98]
    order = [("Alpha", 100_000), ("Bravo", 105_000), ("Charlie", 106_000), ("Delta", 107_000)]
    season = {"schemaVersion": 2, "season": "S23", "events": [
        {"eventId": "e1", "venue": "Testville", "venueOrder": 1, "date": "2026-01-01",
         "races": {"1": _race(order), "2": _race(order)}}]}
    _, card, _ = _cards(tmp_path, season, official)
    alpha = card("alpha")
    assert "100th Cup Racing start — race 2." in alpha
    assert "100th Cup Racing win — race 2." in alpha
    assert "Podium on Cup Racing debut — P2 in race 1." in card("bravo")
    assert "Cup Racing debut — 2 races in the books, best finish P4." in card("delta")
    assert "rookie" not in card("bravo").lower()            # the top-rookie line is gone


def test_welcome_back_after_a_season_away(tmp_path):
    official = (_night("S20", 1, ["Bravo", "Alpha"]) + _night("S21", 1, ["Alpha"])
                + _night("S22", 1, ["Alpha"]))
    _, card, _ = _cards(tmp_path, _season(), official)
    assert "Back on the grid — first race since S20." in card("bravo")
    assert "Back on the grid" not in card("alpha")


def test_first_time_ahead_needs_the_rival_still_running(tmp_path):
    # Charlie finished ahead of Bravo in all 6 earlier races together.
    official = _night("S22", 1, ["Alpha", "Charlie", "Bravo"], races=6)
    _, card, _ = _cards(tmp_path, _season(), official)
    assert ("Finished ahead of Charlie for the first time (race 1), after 6 races together."
            in card("bravo"))

    retired = _season()
    for race in retired["events"][0]["races"].values():
        for e in race["result"]:
            if e["driver"] == "Charlie":
                e["laps"] = 4               # fewer laps than Bravo's 10: Charlie retired
    _, card, _ = _cards(tmp_path / "retired", retired, official)
    assert "for the first time" not in card("bravo")


def test_official_result_for_the_round_beats_on_track(tmp_path):
    # The stewards dropped Bravo to P4 in both races: no first-podium claim, and
    # with the round in the export nothing is provisional.
    order = ["Alpha", "Charlie", "Delta", "Bravo"]
    official = _night("S22", 1, order) + _night("S23", 1, order, races=2)
    info, card, _ = _cards(tmp_path, _season(), official)
    assert "First Cup Racing podium" not in card("bravo")
    assert not any("not in the official export" in n for n in info["notes"])


def test_unmapped_names_get_no_career_facts(tmp_path):
    # Charlie isn't a known league name (an unmapped Steam name): no false debut.
    ds = _write_dataset(tmp_path, _season())
    info = recap.generate(ds, tmp_path / "out", season="S23",
                          official_rows=_night("S22", 1, ["Alpha", "Bravo"]),
                          known_names={"Alpha", "Bravo"})
    assert "debut" not in (tmp_path / "out" / "S23" / "testville" / "charlie.md").read_text()
    assert any(n.startswith("No career facts for Charlie") for n in info["notes"])


def test_split_class_seasons_name_the_class(tmp_path):
    # S14 awards titles per class: Ada's first win is a GT3 class win.
    ds = _write_dataset(tmp_path, _mc_season(), sid="S14")
    official = _night("S13", 1, ["Bree", "Ada", "Cid"])
    recap.generate(ds, tmp_path / "out", season="S14", official_rows=official)
    ada = (tmp_path / "out" / "S14" / "testring" / "ada.md").read_text()
    assert "First Cup Racing win (GT3 class) — race 1." in ada


def test_milestones_skipped_without_the_official_record(tmp_path):
    ds = _write_dataset(tmp_path, _season())
    info = recap.generate(ds, tmp_path / "out", season="S23",
                          official_note="official results not found")
    assert info["milestones"] == 0
    assert info["notes"] == ["Career milestones skipped: official results not found."]


def _two_night_season(night1: dict, night2: dict) -> dict:
    return {"schemaVersion": 2, "season": "S23", "events": [
        {"eventId": "e1", "venue": "Testville", "venueOrder": 1, "date": "2026-01-01", "races": night1},
        {"eventId": "e2", "venue": "Otherton", "venueOrder": 2, "date": "2026-01-08", "races": night2}]}


def test_missing_rounds_are_filled_from_on_track_and_noted(tmp_path):
    # The export stops at S22, so S23 round 1 comes from the dataset (noted).
    # Charlie improves from P3/P3 to P2/P2: best night of the season.
    first = _race([("Alpha", 100_000), ("Bravo", 105_000), ("Charlie", 106_000)])
    better = _race([("Alpha", 100_000), ("Charlie", 104_000), ("Bravo", 105_000)])
    ds = _write_dataset(tmp_path, _two_night_season({"1": first, "2": first},
                                                    {"1": better, "2": better}))
    info = recap.generate(ds, tmp_path / "out", season="S23", round_no=2,
                          official_rows=_night("S22", 1, ["Alpha", "Bravo", "Charlie"]))
    assert any("S23 round 1" in n for n in info["notes"])
    charlie = (tmp_path / "out" / "S23" / "otherton" / "charlie.md").read_text()
    assert "Best race night of S23 so far — average finish 2.0." in charlie


def test_closest_to_the_pace_this_season(tmp_path):
    def night(charlie_best_ms):
        race = _race([("Alpha", 100_000), ("Bravo", 105_000), ("Charlie", 106_000)])
        for e in race["result"]:
            if e["driver"] == "Charlie":
                e["bestLapMs"] = charlie_best_ms
        return {"1": race}
    ds = _write_dataset(tmp_path, _two_night_season(night(63_000), night(61_200)))  # 5.0% -> 2.0%
    recap.generate(ds, tmp_path / "out", season="S23", round_no=2)
    folder = tmp_path / "out" / "S23" / "otherton"
    assert ("Closest to the pace this season — best lap 2.0% off the night's fastest."
            in (folder / "charlie.md").read_text())
    assert "Closest to the pace" not in (folder / "bravo.md").read_text()  # 0% = set the fastest


def test_laps_led_without_the_win(tmp_path):
    race = _race([("Alpha", 100_000), ("Bravo", 105_000), ("Charlie", 106_000)])
    race["positions"] = {"Bravo": [1, 1, 1, 2, 2], "Alpha": [2, 2, 2, 1, 1], "Charlie": [3, 3, 3, 3, 3]}
    season = {"schemaVersion": 2, "season": "S23", "events": [
        {"eventId": "e1", "venue": "Testville", "venueOrder": 1, "date": "2026-01-01",
         "races": {"1": race}}]}
    ds = _write_dataset(tmp_path, season)
    recap.generate(ds, tmp_path / "out", season="S23")
    folder = tmp_path / "out" / "S23" / "testville"
    assert "Led 3 laps of race 1." in (folder / "bravo.md").read_text()
    assert "Led " not in (folder / "alpha.md").read_text()   # the win already says it


def test_places_gained_suppressed_on_reverse_grid(tmp_path):
    # A race where a back-starter nets +4 places with a trusted grid.
    laps = [80_000] * 6
    race = _rich_race([
        ("Front", 3, [3, 3, 3, 3, 3, 3], laps, [[26_000]] * 6),
        ("Climber", 1, [5, 5, 4, 3, 2, 1], laps, [[26_000]] * 6),
        ("Slow1", 4, [4, 4, 4, 4, 4, 4], [90_000] * 6, [[30_000]] * 6),
        ("Slow2", 5, [2, 2, 2, 2, 5, 5], [91_000] * 6, [[30_000]] * 6),
    ])
    race["positionChanges"] = {"Climber": {"gained": 4, "lost": 0, "net": 4},
                               "Front": {"gained": 0, "lost": 0, "net": 0}}
    race["overtakes"] = [{"lap": 5, "driver": "Climber", "passed": "Slow1", "positionsGained": 1},
                         {"lap": 6, "driver": "Climber", "passed": "Slow2", "positionsGained": 1}]
    season = {"schemaVersion": 2, "season": "S23", "events": [
        {"eventId": "e1", "venue": "Testville", "venueOrder": 1,
         "date": "2026-01-01", "races": {"1": race}}]}
    ds = _write_dataset(tmp_path, season)

    # normal grid: places-gained is a valid story
    recap.generate(ds, tmp_path / "normal", season="S23")
    assert "Net +4 places" in (tmp_path / "normal" / "S23" / "testville" / "climber.md").read_text()

    # reverse grid: it's misleading, so it's dropped (late-race charge stands in)
    recap.generate(ds, tmp_path / "rev", season="S23", reverse_grid_seasons=["S23"])
    climber = (tmp_path / "rev" / "S23" / "testville" / "climber.md").read_text()
    assert "Net +" not in climber
    assert "Late-race charge" in climber


# --------------------------------------------------------------------------- #
# Battles, lap-1 recoveries, season head-to-head, --short, and the review fixes
# --------------------------------------------------------------------------- #

from race_processor import career  # noqa: E402


def _event_season(*races, sid="S23") -> dict:
    return {"schemaVersion": 2, "season": sid, "events": [
        {"eventId": "e1", "venue": "Testville", "venueOrder": 1, "date": "2026-01-01",
         "races": {str(i): r for i, r in enumerate(races, 1)}}]}


def _lap_race(cars, *, grid=None, overtakes=(), source="qualifying", conf="high") -> dict:
    """A race from (driver, [lap ms, ...]) pairs. Finishing order and the
    position after each lap follow from the lap times, as in the processor."""
    laps = dict(cars)
    cum = {d: [sum(t[:i + 1]) for i in range(len(t))] for d, t in laps.items()}
    order = sorted(cum, key=lambda d: (-len(cum[d]), cum[d][-1]))
    trace = {d: [] for d in cum}
    for i in range(max(len(c) for c in cum.values())):
        done = {d: min(len(cum[d]), i + 1) for d in cum}
        for p, d in enumerate(sorted(cum, key=lambda d: (-done[d], cum[d][done[d] - 1])), 1):
            trace[d].append(p)
    result = [{"driver": d, "driverKey": d, "position": p, "totalTimeMs": cum[d][-1],
               "laps": len(cum[d]), "bestLapMs": min(laps[d])} for p, d in enumerate(order, 1)]
    return {"grid": grid or order, "gridSource": source, "gridConfidence": conf,
            "positionChanges": None, "drivers": {d: {"driver": d, "car": "F1"} for d in cum},
            "result": result, "overtakes": list(overtakes), "contacts": [], "cuts": {},
            "laps": laps, "positions": trace}


def _bullets(text: str) -> list[str]:
    return [line[2:] for line in text.splitlines() if line.startswith("- ")]


def test_consistency_ignores_the_standing_start_in_a_five_lap_race():
    # Josie's real S26a race 1: the start lap is 8s slower than the rest. It used
    # to be kept (fewer than five laps left), so everyone read as ±3-10s.
    cv, sd = recap._night_spread([[122_502, 114_920, 115_531, 114_756, 114_718]])
    assert cv < 0.5 and sd < 400
    assert recap._night_spread([[122_502, 114_920, 115_531]]) is None   # one comparison isn't enough


def test_consistency_combines_short_races_and_skips_incidents():
    # Three 3-lap races: 2 racing laps each, one comparison per race -> quoted.
    three_lap = [[122_000, 115_000, 115_400]] * 3
    cv, sd = recap._night_spread(three_lap)
    assert round(sd) == 283 and cv < 0.3        # laps 0.4s apart: spread 0.28s
    # A 2-lap race (Nordschleife) has one racing lap: nothing to compare, adds nothing.
    assert recap._night_spread([[530_000, 500_000]] * 4) is None
    assert recap._night_spread(three_lap + [[530_000, 500_000]]) == (cv, sd)
    # A lap 12% off the best (a spin, an off) is an incident, not inconsistency.
    clean = [[122_000, 115_000, 115_300, 115_100, 115_200]]
    with_spin = [[122_000, 115_000, 115_300, 128_800, 115_100, 115_200]]
    assert recap._night_spread(with_spin) == recap._night_spread(clean)


def test_chasing_down_and_passing_a_rival(tmp_path):
    # Bea sits 0.3s behind Al for three laps, passes on lap 4 and wins.
    race = _lap_race([("Al", [60_000, 60_000, 60_000, 61_000, 61_000]),
                      ("Bea", [60_300, 60_000, 60_000, 59_800, 60_000]),
                      ("Cy", [62_000] * 5)])
    ds = _write_dataset(tmp_path, _event_season(race))
    recap.generate(ds, tmp_path / "out", season="S23")
    folder = tmp_path / "out" / "S23" / "testville"
    assert ("Passed Al on lap 4 of race 1 after chasing within a second for 3 laps."
            in (folder / "bea.md").read_text())
    # the side that lost the battle still gets it on their card, told from their side
    assert "Held off Bea for 3 laps in race 1 — never more than 0.3s apart." in (folder / "al.md").read_text()
    assert ("Race 1, laps 1–4: Bea chased Al within a second and passed on lap 4."
            in (folder / "_everyone.md").read_text())


def test_two_battle_lines_per_card_but_every_battle_in_everyone(tmp_path):
    # Dee keeps a different rival within a second for all 10 laps of each race.
    races = [_race([("Dee", 100_000), (rival, 100_000 + gap), ("Far1", 150_000), ("Far2", 160_000)])
             for rival, gap in (("Xan", 900), ("Yul", 800), ("Zed", 700))]
    ds = _write_dataset(tmp_path, _event_season(*races))
    recap.generate(ds, tmp_path / "out", season="S23")
    folder = tmp_path / "out" / "S23" / "testville"
    dee = _bullets((folder / "dee.md").read_text())
    duels = [b for b in dee if b.startswith(("Kept ", "Passed ", "Photo finish", "Held off", "Closest scrap"))]
    assert len(duels) == 2
    everyone = (folder / "_everyone.md").read_text()
    for rival in ("Xan", "Yul", "Zed"):
        assert f"Dee kept {rival} behind to the flag" in everyone
    assert ("Chased Dee for all 10 laps of race 1 — never more than 0.9s behind, 0.900s at the flag."
            in (folder / "xan.md").read_text())          # the battle is on the rival's card too


def _recovery_race(grid, overtakes):
    # R has a bad lap 1 (P6), then passes E, D and C to finish P3.
    laps = {"A": [60_000] * 5, "B": [60_500] * 5,
            "C": [61_000] + [60_700] * 4, "D": [61_500] + [60_800] * 4,
            "E": [62_000] + [60_900] * 4, "R": [62_500] + [60_150] * 4,
            "F": [63_000] + [61_500] * 4, "H": [63_500] + [62_000] * 4}
    return _lap_race(list(laps.items()), grid=grid, overtakes=overtakes)


_R_PASSES = [{"lap": 2, "driver": "R", "passed": "E"}, {"lap": 3, "driver": "R", "passed": "D"},
             {"lap": 4, "driver": "R", "passed": "C"}]


def test_lap1_recovery(tmp_path):
    race = _recovery_race(["A", "R", "B", "C", "D", "E", "F", "H"], _R_PASSES)   # R starts P2
    ds = _write_dataset(tmp_path, _event_season(race))
    recap.generate(ds, tmp_path / "out", season="S23")
    assert ("Recovered from P6 after lap 1 to P3 at the flag in race 1."
            in (tmp_path / "out" / "S23" / "testville" / "r.md").read_text())


def test_no_recovery_without_a_bad_lap1_or_real_passes(tmp_path):
    # From the back of the grid (P8 -> P6 on lap 1) it's progress, not a recovery:
    # on a reverse grid that's every fast car, every week.
    from_back = _recovery_race(["A", "B", "C", "D", "E", "F", "H", "R"], _R_PASSES)
    # A bad lap 1 but no passes: the places came from elsewhere (cars retiring).
    no_passes = _recovery_race(["A", "R", "B", "C", "D", "E", "F", "H"], [])
    for i, race in enumerate((from_back, no_passes)):
        ds = _write_dataset(tmp_path / str(i), _event_season(race))
        recap.generate(ds, tmp_path / str(i) / "out", season="S23")
        assert "Recovered" not in (tmp_path / str(i) / "out" / "S23" / "testville" / "r.md").read_text()


def test_late_charge_counts_passes_not_retirements(tmp_path):
    season = _rich_season()
    season["events"][0]["races"]["1"]["overtakes"] = []   # Dan's places came from cars dropping out
    ds = _write_dataset(tmp_path, season)
    recap.generate(ds, tmp_path / "out", season="S23")
    assert "Late-race charge" not in (tmp_path / "out" / "S23" / "testville" / "dan.md").read_text()


def test_lap1_passes_count_only_off_a_qualifying_grid(tmp_path):
    # Any other grid is inferred (S26a's race 2 was assumed reversed, wrongly).
    def card(source):
        race = _race([("Fast", 100_000)] + [(f"S{i}", 130_000 + i * 1_000) for i in range(1, 6)])
        race["gridSource"] = source
        race["overtakes"] = ([{"lap": 1, "driver": "Fast", "passed": f"S{i}"} for i in range(1, 6)]
                             + [{"lap": 3, "driver": "Fast", "passed": "S1"}])
        ds = _write_dataset(tmp_path / source, _event_season(race))
        recap.generate(ds, tmp_path / source / "out", season="S23")
        return (tmp_path / source / "out" / "S23" / "testville" / "fast.md").read_text()
    assert "on-track passes" not in card("reversed-previous")   # 1 pass from lap 2 on
    assert "6 on-track passes across the weekend." in card("qualifying")


def _season_career(before_rows, now_rows, *, sid="S23", split=False, classes=None):
    S = career.Start
    before, now = {}, {}
    for vo, race, driver, pos in before_rows:
        before.setdefault(driver, []).append(S(sid, vo, race, pos))
    for race, driver, pos in now_rows:
        now.setdefault(driver, []).append(S(sid, 2, race, pos, provisional=True))
    return career.Career(sid=sid, target_vo=2, before=before, now=now,
                         nights=[(sid, 1), (sid, 2)], seasons=[sid], split=split,
                         split_seasons=frozenset({sid}) if split else frozenset(),
                         now_provisional=True, classes=classes or {})


def test_season_head_to_head_looks_both_ways_from_the_edges():
    # Night 1: A B C D E in every race. Tonight: A B C E D. Season order A B C D E
    # (D and E tie on average; D was the stronger before tonight).
    before = [(1, r, d, p) for r in range(1, 5) for p, d in enumerate("ABCDE", 1)]
    now = [(r, d, p) for r in range(1, 5) for p, d in enumerate("ABCED", 1)]
    c = _season_career(before, now)
    h2h = {d: career._season_h2h(d, c) for d in "ABCDE"}
    assert h2h["A"].text == "Ahead of B in 8 of 8 races together this season."      # top looks down
    assert h2h["C"].text == "Ahead of D in 8 of 8 races together this season."      # trails B, so D
    assert h2h["E"].text == "Level with D this season — ahead in 4 of 8 races together."  # bottom looks up
    assert h2h["D"] is None    # level with E, but E's record isn't stronger; never "behind"


def test_season_head_to_head_needs_two_nights_and_the_same_class():
    tonight_only = _season_career([], [(r, d, p) for r in range(1, 5) for p, d in enumerate("AB", 1)])
    assert career._season_h2h("A", tonight_only) is None
    before = [(1, r, d, p) for r in range(1, 5) for p, d in enumerate("AB", 1)]
    now = [(r, d, p) for r in range(1, 5) for p, d in enumerate("AB", 1)]
    split = _season_career(before, now, split=True, classes={"A": "GT3", "B": "Hypercar"})
    assert career._season_h2h("A", split) is None
    same = _season_career(before, now, split=True, classes={"A": "GT3", "B": "GT3"})
    assert career._season_h2h("A", same).text == "Ahead of B in 8 of 8 races together this season."


def test_first_time_ahead_counts_same_class_races_of_split_seasons():
    # B was ahead of A once in S24a (split). Then A was ahead in 5 S25 races.
    # Tonight B is ahead: only a "first time" if S24a doesn't count.
    S = career.Start

    def c(classes):
        before = {"A": [S("S24a", 1, 1, 2)] + [S("S25", 1, r, 1) for r in range(1, 6)],
                  "B": [S("S24a", 1, 1, 1)] + [S("S25", 1, r, 2) for r in range(1, 6)]}
        now = {"A": [S("S26a", 1, 1, 2, provisional=True, laps=5)],
               "B": [S("S26a", 1, 1, 1, provisional=True, laps=5)]}
        return career.Career(sid="S26a", target_vo=1, before=before, now=now,
                             nights=[("S24a", 1), ("S25", 1), ("S26a", 1)],
                             seasons=["S24a", "S25", "S26a"], split=False,
                             split_seasons=frozenset({"S24a"}), now_provisional=True,
                             season_classes={"S24a": classes})
    assert career._first_time_ahead("B", c({"A": "GT3", "B": "GT3"})) is None        # same class: not a first
    assert career._first_time_ahead("B", c({"A": "GT3"})) is None                     # unknown class: not safe
    fact, rival = career._first_time_ahead("B", c({"A": "GT3", "B": "Hypercar"}))    # other class: doesn't count
    assert rival == "A" and "after 5 races together" in fact.text


def test_short_keeps_the_top_five_lines(tmp_path):
    ds = _write_dataset(tmp_path, _season())
    recap.generate(ds, tmp_path / "long", season="S23")
    recap.generate(ds, tmp_path / "short", season="S23", short=True)
    long = _bullets((tmp_path / "long" / "S23" / "testville" / "bravo.md").read_text())
    short = _bullets((tmp_path / "short" / "S23" / "testville" / "bravo.md").read_text())
    assert len(long) > recap.SHORT_LINES and short == long[:recap.SHORT_LINES]


def test_filler_is_never_promoted_above_stronger_lines():
    A = recap.Anecdote
    head, supports, more = recap._rank([A("a", "competence", 89, "x"), A("b", "competence", 74, "y"),
                                        A("laps", "floor", 15, "z"), A("c", "progress", 50, "w")])
    assert [s.kind for s in supports] == ["c"]
    assert [m.kind for m in more] == ["b", "laps"]


def test_clean_weekend_claims_no_contact_only(tmp_path):
    # The result files have never logged a cut, so the line never claims "no cuts".
    season = _season()
    season["events"][0]["races"]["1"]["contacts"] = [{"lap": None, "driver1": "Alpha", "driver2": "Charlie"}]
    ds = _write_dataset(tmp_path, season)
    recap.generate(ds, tmp_path / "out", season="S23")
    folder = tmp_path / "out" / "S23" / "testville"
    bravo = (folder / "bravo.md").read_text()
    assert "Clean weekend — no contact with another car in 20 laps." in bravo
    assert "cut" not in bravo
    assert "Clean weekend" not in (folder / "alpha.md").read_text()


def test_closest_scrap_needs_to_be_within_three_seconds(tmp_path):
    ds = _write_dataset(tmp_path, _season())   # Alpha won both by 5s
    recap.generate(ds, tmp_path / "out", season="S23")
    assert "Closest scrap" not in (tmp_path / "out" / "S23" / "testville" / "alpha.md").read_text()


def test_a_sweep_means_every_race_of_the_night(tmp_path):
    season = _season()
    season["events"][0]["races"]["3"] = _race([("Bravo", 100_000), ("Charlie", 106_000)])  # Alpha absent
    ds = _write_dataset(tmp_path, season)
    recap.generate(ds, tmp_path / "out", season="S23")
    alpha = (tmp_path / "out" / "S23" / "testville" / "alpha.md").read_text()
    assert "Clean sweep" not in alpha and "2 race wins at Testville." in alpha


def test_a_retired_car_is_not_on_the_podium(tmp_path):
    # Charlie stops after lap 1 but is still listed third of three.
    season = _season()
    for race in season["events"][0]["races"].values():
        race["laps"]["Charlie"] = race["laps"]["Charlie"][:1]
        for e in race["result"]:
            if e["driver"] == "Charlie":
                e["laps"] = 1
    official = _night("S22", 1, ["Alpha", "Bravo", "Delta", "Charlie"])   # never on a podium
    _, card, _ = _cards(tmp_path, season, official)
    charlie = card("charlie")
    assert "odium" not in charlie                 # no weekend podium, no "first podium"


def test_crowns_say_joint_on_a_tie_and_need_a_pack_of_three(tmp_path):
    def pack_race(n_pack):
        cars = [("P1", 100_000), ("P2", 110_000), ("P3", 120_000)]
        cars += [(f"M{i}", 130_000 + i * 10_000) for i in range(1, n_pack + 1)]
        race = _race(cars)
        victim = {"M1": "M2", "M2": "M1"} if n_pack == 2 else {"M1": "M3", "M2": "M3"}
        race["overtakes"] = [{"lap": 2 + k, "driver": d, "passed": victim[d]}
                             for d in ("M1", "M2") for k in range(3)]
        return race
    ds = _write_dataset(tmp_path / "three", _event_season(pack_race(3)))
    recap.generate(ds, tmp_path / "three" / "out", season="S23")
    m1 = (tmp_path / "three" / "out" / "S23" / "testville" / "m1.md").read_text()
    assert "Joint-most on-track passes in the midfield (3)." in m1
    ds = _write_dataset(tmp_path / "two", _event_season(pack_race(2)))
    recap.generate(ds, tmp_path / "two" / "out", season="S23")
    assert "midfield" not in (tmp_path / "two" / "out" / "S23" / "testville" / "m1.md").read_text()


def test_sector_crown_ignores_laps_with_a_cut(tmp_path):
    season = _rich_season()
    season["events"][0]["races"]["1"]["cuts"] = {"Dan": [1] * 6}   # every Dan lap was cut
    ds = _write_dataset(tmp_path, season)
    recap.generate(ds, tmp_path / "out", season="S23")
    assert "Fastest through Sector" not in (tmp_path / "out" / "S23" / "testville" / "dan.md").read_text()


def test_best_night_not_claimed_around_a_retirement(tmp_path):
    first = _race([("Alpha", 100_000), ("Bravo", 105_000), ("Charlie", 106_000)])
    better = _race([("Alpha", 100_000), ("Charlie", 104_000), ("Bravo", 105_000)])
    retired = _race([("Alpha", 100_000), ("Bravo", 105_000), ("Charlie", 106_000)])
    retired["laps"]["Charlie"] = retired["laps"]["Charlie"][:1]
    for e in retired["result"]:
        if e["driver"] == "Charlie":
            e["laps"] = 1
    ds = _write_dataset(tmp_path, _two_night_season({"1": first, "2": first},
                                                    {"1": better, "2": better, "3": retired}))
    recap.generate(ds, tmp_path / "out", season="S23", round_no=2,
                   official_rows=_night("S22", 1, ["Alpha", "Bravo", "Charlie"]))
    charlie = (tmp_path / "out" / "S23" / "otherton" / "charlie.md").read_text()
    assert "Best race night" not in charlie      # P2, P2 and a retirement isn't a 2.0 night


def test_no_card_for_a_driver_who_qualified_but_did_not_race(tmp_path):
    season = _season()
    season["events"][0]["races"]["1"]["grid"].append("Ghost")   # on the grid, in no result
    ds = _write_dataset(tmp_path, season)
    info = recap.generate(ds, tmp_path / "out", season="S23")
    assert info["drivers"] == 3
    assert not (tmp_path / "out" / "S23" / "testville" / "ghost.md").exists()


# --------------------------------------------------------------------------- #
# Fixes from the independent review
# --------------------------------------------------------------------------- #

def test_passing_a_car_in_trouble_or_one_you_hit_is_not_a_pass(tmp_path):
    # Cy passes Bo three times: on the lap Bo lost 20% (an incident), after the
    # two touched, and once cleanly. Only the clean one is a pass.
    def race(slow_lap=None, touch=False):
        r = _race([("Al", 100_000), ("Cy", 115_000), ("Bo", 130_000)])   # far apart: no battle lines
        if slow_lap:
            r["laps"]["Bo"][slow_lap - 1] = int(r["laps"]["Bo"][slow_lap - 1] * 1.2)
        if touch:
            r["contacts"] = [{"lap": None, "driver1": "Cy", "driver2": "Bo", "impactSpeed": 30}]
        r["overtakes"] = [{"lap": 4, "driver": "Cy", "passed": "Bo", "positionsGained": 1}]
        return r
    ds = _write_dataset(tmp_path, _event_season(race(slow_lap=4), race(touch=True), race()))
    recap.generate(ds, tmp_path / "out", season="S23")
    cy = (tmp_path / "out" / "S23" / "testville" / "cy.md").read_text()
    assert "Passed Bo in race 3 and finished ahead." in cy
    assert "race 1 and finished" not in cy and "race 2 and finished" not in cy


def test_recovery_needs_a_qualifying_grid(tmp_path):
    race = _recovery_race(["A", "R", "B", "C", "D", "E", "F", "H"], _R_PASSES)
    race["gridSource"] = "reversed-previous"   # an inferred grid can be wrong (S26a race 2)
    ds = _write_dataset(tmp_path, _event_season(race))
    recap.generate(ds, tmp_path / "out", season="S23")
    assert "Recovered" not in (tmp_path / "out" / "S23" / "testville" / "r.md").read_text()


def test_a_car_that_stopped_before_the_flag_has_no_finish(tmp_path):
    # Charlie did 5 of 6 laps but stopped before Alpha finished: listed P3, but
    # retired. Echo, a lap down and still running when Alpha finished, took the flag.
    race = _lap_race([("Alpha", [60_000] * 6), ("Bravo", [61_000] * 6), ("Charlie", [61_000] * 5),
                      ("Echo", [75_000] * 5), ("Fox", [76_000] * 5)])
    assert [e["driver"] for e in race["result"]][:3] == ["Alpha", "Bravo", "Charlie"]
    assert career.flag_takers(race) == {"Alpha", "Bravo", "Echo", "Fox"}
    ds = _write_dataset(tmp_path, _event_season(race))
    recap.generate(ds, tmp_path / "out", season="S23")
    assert "odium" not in (tmp_path / "out" / "S23" / "testville" / "charlie.md").read_text()


def test_no_win_or_podium_for_beating_nobody(tmp_path):
    # S14-style split season: Cid is the only Street car, Bree is P2 of 2 in GT3.
    ds = _write_dataset(tmp_path, _mc_season(), sid="S14")
    recap.generate(ds, tmp_path / "out", season="S14")
    folder = tmp_path / "out" / "S14" / "testring"
    assert "win" not in (folder / "cid.md").read_text().lower()
    assert "odium" not in (folder / "bree.md").read_text()
    assert "Clean sweep of GT3" in (folder / "ada.md").read_text()   # Ada beat Bree: a real win


def test_pace_line_names_the_class_and_never_prints_zero():
    assert (recap._pace_fact({1: 5.0, 2: 2.0}, 2, "GT3").text
            == "Closest to the pace this season — best lap 2.0% off the fastest GT3 lap of the night.")
    assert recap._pace_fact({1: 0.5, 2: 0.03}, 2) is None     # would print as 0.0%


def test_best_night_needs_a_full_night(tmp_path):
    full = _race([("Alpha", 100_000), ("Bravo", 105_000), ("Charlie", 106_000)])
    two = _race([("Alpha", 100_000), ("Charlie", 104_000), ("Bravo", 105_000)])
    without = _race([("Alpha", 100_000), ("Bravo", 105_000)])
    ds = _write_dataset(tmp_path, _two_night_season(
        {str(r): full for r in range(1, 5)}, {"1": two, "2": two, "3": without, "4": without}))
    official = _night("S22", 1, ["Alpha", "Bravo", "Charlie"]) + _night("S23", 1, ["Alpha", "Bravo", "Charlie"])
    recap.generate(ds, tmp_path / "out", season="S23", round_no=2, official_rows=official)
    charlie = (tmp_path / "out" / "S23" / "otherton" / "charlie.md").read_text()
    assert "Best race night" not in charlie      # two races of four isn't a night to compare


def _four_car_season():
    order = [("Alpha", 100_000), ("Bravo", 105_000), ("Charlie", 106_000), ("Delta", 107_000)]
    return {"schemaVersion": 2, "season": "S23", "events": [
        {"eventId": "e1", "venue": "Testville", "venueOrder": 1, "date": "2026-01-01",
         "races": {"1": _race(order), "2": _race(order)}}]}


def test_exported_round_uses_the_official_result(tmp_path):
    # On track Bravo was P2 twice; the stewards dropped race 1 to P4.
    official = (_night("S22", 1, ["Alpha", "Bravo", "Charlie", "Delta"])          # Bravo has podiumed before
                + [_off("S23", 1, 1, d, p) for p, d in enumerate(["Alpha", "Charlie", "Delta", "Bravo"], 1)]
                + [_off("S23", 1, 2, d, p) for p, d in enumerate(["Alpha", "Bravo", "Charlie", "Delta"], 1)])
    info, card, _ = _cards(tmp_path, _four_car_season(), official)
    assert "Podium in race 2 — P2." in card("bravo")
    assert "2 podiums" not in card("bravo")


def test_a_driver_missing_from_the_official_round_is_flagged(tmp_path):
    # The S22 "Joyce" case: the official round has someone else in that seat.
    official = (_night("S22", 1, ["Alpha", "Bravo", "Charlie", "Delta"])
                + _night("S23", 1, ["Alpha", "Bravo", "Delta", "Winston"], races=2))
    info, card, _ = _cards(tmp_path, _four_car_season(), official)
    assert any(n.startswith("Not in the official results for this round: Charlie") for n in info["notes"])
    assert "odium" not in card("charlie")


def test_a_missing_result_file_is_noted_and_no_sweep_is_claimed(tmp_path):
    ds = _write_dataset(tmp_path, _season())          # 2 races saved; the season runs 4 a night
    info = recap.generate(ds, tmp_path / "out", season="S23", races_per_round={"S23": 4})
    assert any("has 2 of this night's 4 races" in n for n in info["notes"])
    alpha = (tmp_path / "out" / "S23" / "testville" / "alpha.md").read_text()
    assert "Clean sweep" not in alpha and "2 race wins at Testville." in alpha
    assert "racing laps" not in alpha


def test_first_time_ahead_ignores_a_rival_who_retired_on_track_in_an_exported_round(tmp_path):
    # Officially Charlie is listed behind Bravo, but on track Charlie stopped
    # after a lap both races: beating a car that retired isn't a first.
    season = _season()
    for race in season["events"][0]["races"].values():
        race["laps"]["Charlie"] = race["laps"]["Charlie"][:1]
        for e in race["result"]:
            if e["driver"] == "Charlie":
                e["laps"] = 1
    official = (_night("S22", 1, ["Alpha", "Charlie", "Bravo"], races=6)
                + _night("S23", 1, ["Alpha", "Bravo", "Charlie"], races=2))
    _, card, _ = _cards(tmp_path, season, official)
    assert "for the first time" not in card("bravo")


def test_photo_finish_only_when_it_was_one(tmp_path):
    # Charlie closes a 1.2s gap on the last lap to finish 0.3s behind: close at
    # the line, but no battle before it.
    season = _season()
    race = season["events"][0]["races"]["2"]
    race["laps"]["Charlie"] = [11_700] + [10_500] * 8 + [9_600]
    for e in race["result"]:
        if e["driver"] == "Charlie":
            e["totalTimeMs"] = 105_300
    ds = _write_dataset(tmp_path, season)
    recap.generate(ds, tmp_path / "out", season="S23")
    charlie = (tmp_path / "out" / "S23" / "testville" / "charlie.md").read_text()
    assert "Just 0.300s behind Bravo at the line (race 2)." in charlie
    assert "Photo finish" not in charlie


def test_real_battles_win_the_two_battle_slots():
    A = recap.Anecdote
    kept = recap._cap_battles([A("signature_pass", "competence", 62, "pass"),
                               A("close_battle", "relatedness", 64, "scrap"),
                               A("battle_chase", "competence", 58, "chase"),
                               A("laps", "floor", 15, "laps")])
    assert [a.text for a in kept] == ["scrap", "chase", "laps"]   # the lone pass makes way
    kept = recap._cap_battles([A("photo_finish", "relatedness", 86, "photo"),
                               A("battle_held", "competence", 65, "held"),
                               A("battle_defend", "competence", 58, "defend")])
    assert [a.text for a in kept] == ["held", "defend"]           # two battles beat a close finish


def test_league_note_shows_in_the_round_notes_briefing_and_named_card(tmp_path):
    season = _season()
    season["events"][0]["races"]["2"]["notes"] = [
        {"text": "Alpha took a different car entry and asked that his win be forfeited.",
         "drivers": ["Alpha"]}]
    ds = _write_dataset(tmp_path, season)
    out = tmp_path / "out"
    info = recap.generate(ds, out, season="S23", short=True)
    line = "Race 2: Alpha took a different car entry and asked that his win be forfeited."
    folder = out / "S23" / "testville"
    assert info["notes"][0] == line
    assert f"_{line}_" in (folder / "_everyone.md").read_text()
    assert f"_{line}_" in (folder / "_midfield.md").read_text()
    assert f"_{line}_" in (folder / "alpha.md").read_text()      # shown even with --short
    assert line not in (folder / "bravo.md").read_text()          # only on the named driver's card


def test_two_race_night_entered_twice_maps_onto_the_real_races(tmp_path):
    # League rule: a two-race night runs each race at double length and enters
    # it twice in the official results (R1 = R2, R3 = R4), so it scores double.
    # Here Alpha forfeited race 2, so officially Bravo won it.
    history = _night("S22", 1, ["Alpha", "Charlie", "Bravo"])
    race1, race2 = ["Alpha", "Bravo", "Charlie"], ["Bravo", "Charlie", "Alpha"]
    tonight = [_off("S23", 1, r, d, i + 1)
               for r, order in ((1, race1), (2, race1), (3, race2), (4, race2))
               for i, d in enumerate(order)]
    ds = _write_dataset(tmp_path, _season())
    info = recap.generate(ds, tmp_path / "out", season="S23", official_rows=history + tonight,
                          races_per_round={"S23": 4})
    folder = tmp_path / "out" / "S23" / "testville"
    assert "First Cup Racing win — race 2." in (folder / "bravo.md").read_text()   # the real race, not R3
    assert not any("result file" in n for n in info["notes"])                     # two races, none missing
    assert "Clean sweep" not in (folder / "alpha.md").read_text()                  # the forfeit holds


def test_entered_twice_needs_every_pair_identical():
    from race_processor.career import Start, _entered_twice
    s = lambda race, pos: Start("S1", 1, race, pos)
    assert _entered_twice({"A": [s(1, 1), s(2, 1), s(3, 2), s(4, 2)], "B": [s(1, 2), s(2, 2)]})
    assert not _entered_twice({"A": [s(1, 1), s(2, 2), s(3, 2), s(4, 2)]})   # R1 != R2
    assert not _entered_twice({"A": [s(1, 1), s(2, 1), s(3, 2)]})            # R4 missing


def test_first_win_since_headlines_the_card_like_a_win(tmp_path):
    # "First win since S20" replaces the plain "Race win" line, so it must rank
    # like one, not sink below "Best result of the season so far".
    # Bravo's one earlier win: S20 race 1 (so tonight's is his 2nd, no count milestone)
    history = ([_off("S20", 1, 1, d, i + 1) for i, d in enumerate(["Bravo", "Alpha", "Charlie"])]
               + [_off("S20", 1, r, d, i + 1) for r in (2, 3, 4)
                  for i, d in enumerate(["Alpha", "Charlie", "Bravo"])]
               + _night("S21", 1, ["Alpha", "Charlie", "Bravo"])
               + _night("S22", 1, ["Alpha", "Charlie", "Bravo"]))
    tonight = ([_off("S23", 1, 1, d, i + 1) for i, d in enumerate(["Bravo", "Alpha", "Charlie"])]
               + [_off("S23", 1, 2, d, i + 1) for i, d in enumerate(["Alpha", "Bravo", "Charlie"])])
    _, card, _ = _cards(tmp_path, _season(), history + tonight)
    bullets = [line for line in card("bravo").splitlines() if line.startswith("- ")]
    assert bullets[0] == "- First win since S20 — race 1."
    assert "Race win" not in card("bravo")          # not said twice
