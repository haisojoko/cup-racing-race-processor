"""CLI entry point for the race processor.

Workflow: drop AC server result JSONs into inbox/<Season>/ folders, then run
``race-processor ingest``. It scans every season folder, groups sessions into
events, infers grids, writes an additive per-season dataset, and publishes it
to the configured consumer repos.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

from . import config as config_mod
from . import dataset as ds
from . import processor
from .events import group_events
from .inbox import scan_season

SEASON_RANGE = range(1, 25)  # base seasons S1..S24 created up front
_SEASON_RE = re.compile(r"^S(\d+)([a-z]?)$", re.IGNORECASE)


def _ensure_season_folders(inbox_dir: Path) -> None:
    """Create base SN folders, but never alongside a split variant.

    If the user has made split folders for a season (e.g. S18a/S18b, or
    S24a/S24b), the plain SN folder is intentionally omitted — creating an
    empty SN next to the splits would just be clutter.
    """
    existing_numbers = set()
    if inbox_dir.exists():
        for d in inbox_dir.iterdir():
            m = _SEASON_RE.match(d.name)
            if d.is_dir() and m and m.group(2):  # a suffixed (split) folder
                existing_numbers.add(int(m.group(1)))
    for n in SEASON_RANGE:
        if n in existing_numbers:
            continue
        (inbox_dir / f"S{n}").mkdir(parents=True, exist_ok=True)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="race-processor",
        description="Process Assetto Corsa race results into the Cup Racing dataset.",
    )
    parser.add_argument("--config", type=Path, default=None, help="Path to config.json")
    sub = parser.add_subparsers(dest="command")

    ing = sub.add_parser("ingest", help="Scan inbox, build dataset, publish (the main command)")
    ing.add_argument("--dry-run", action="store_true", help="Report only; write nothing")
    ing.add_argument("--no-publish", action="store_true", help="Build dataset but don't publish")

    reb = sub.add_parser("rebuild", help="Rebuild every season from scratch (drops stale events)")
    reb.add_argument("--dry-run", action="store_true", help="Report only; write nothing")
    reb.add_argument("--no-publish", action="store_true", help="Build dataset but don't publish")

    sub.add_parser("publish", help="Copy the dataset to configured destinations only")

    ros = sub.add_parser("roster", help="List every driver GUID + names seen (to fill in driverNames)")
    ros.add_argument("-o", "--output", type=Path, default=None,
                     help="Write a driver_roster.json template (default: print a summary)")

    rec = sub.add_parser("recap", help="Write per-driver encouraging weekend cards from the dataset")
    rec.add_argument("--season", default=None, help="Season ID, e.g. S23 (default: latest with races)")
    rec.add_argument("--round", type=int, default=None, dest="round_no", metavar="N",
                     help="Venue number within the season, 1-based (default: the latest round)")
    rec.add_argument("--driver", default=None, help="Only write this one driver's card")
    rec.add_argument("--out", type=Path, default=None, help="Output folder (default: <root>/recap)")
    rec.add_argument("--midfield-only", action="store_true",
                     help="Write only the midfield briefing, not per-driver cards")
    rec.add_argument("--all-rounds", action="store_true", dest="all_rounds",
                     help="Every round of the season, not just the latest one")
    rec.add_argument("--short", action="store_true",
                     help="Keep each card to its top 5 lines (default: every true highlight)")

    args = parser.parse_args(argv)

    if args.command == "ingest":
        _run_build(args.config, dry_run=args.dry_run, no_publish=args.no_publish, rebuild=False)
    elif args.command == "rebuild":
        _run_build(args.config, dry_run=args.dry_run, no_publish=args.no_publish, rebuild=True)
    elif args.command == "publish":
        _run_publish(args.config)
    elif args.command == "roster":
        _run_roster(args.config, args.output)
    elif args.command == "recap":
        _run_recap(args.config, season=args.season, round_no=args.round_no,
                   driver=args.driver, out=args.out, midfield_only=args.midfield_only,
                   all_rounds=args.all_rounds, short=args.short)
    else:
        parser.print_help()


def _resolve_root(config_path: Path | None) -> Path:
    if config_path is not None:
        return config_path.parent.resolve()
    return Path.cwd()


def _load_config(config_path: Path | None):
    if config_path is not None:
        if not config_path.exists():
            config_mod.write_default_config(config_path)
            print(f"Created {config_path}")
        return config_mod.load_config(config_path)
    return config_mod.load_or_create_config(Path.cwd())


def _season_dirs(inbox_dir: Path) -> list[Path]:
    if not inbox_dir.exists():
        return []
    return sorted(
        (d for d in inbox_dir.iterdir() if d.is_dir() and _SEASON_RE.match(d.name)),
        key=lambda d: _season_sort_key(d.name),
    )


def _season_sort_key(name: str) -> tuple[int, str]:
    m = _SEASON_RE.match(name)
    return (int(m.group(1)), m.group(2).lower()) if m else (9999, name)


def _run_build(config_path: Path | None, *, dry_run: bool, no_publish: bool, rebuild: bool) -> None:
    cfg = _load_config(config_path)
    processor.configure_name_map(cfg.driver_names)
    processor.configure_aliases(cfg.driver_aliases)
    processor.configure_shared_guids(cfg.shared_guids)
    processor.configure_guest_slot_names(cfg.guest_slot_names)
    fingerprint = cfg.fingerprint()

    if not dry_run:
        _ensure_season_folders(cfg.inbox_dir)

    mode = "REBUILD" if rebuild else "INGEST"
    print(f"[{mode}] inbox={cfg.inbox_dir}  dataset={cfg.dataset_dir}")
    if dry_run:
        print("(dry run — nothing will be written)")

    season_ids = {d.name for d in _season_dirs(cfg.inbox_dir)}
    seasons_out_dir = cfg.dataset_dir / "seasons"
    if seasons_out_dir.exists():
        season_ids.update(p.stem for p in seasons_out_dir.glob("*.json"))

    any_written = False
    total_events = 0
    for season_id in sorted(season_ids, key=_season_sort_key):
        processor.set_current_season(season_id)
        folder = cfg.inbox_dir / season_id
        scan = scan_season(folder, cfg.restart_window_minutes) if folder.exists() else _empty_scan()

        for drop in scan.dropped:
            print(f"  WARNING [{season_id}] dropped {drop['file']}: {drop['reason']} — {drop['detail']}")
        for un in scan.unprocessed:
            print(f"  WARNING [{season_id}] unprocessed {un['file']}: {un['reason']} — {un['detail']}")

        current_events = group_events(scan.sessions, cfg.event_gap_hours, cfg.track_display_names)
        existing = ds.load_season(cfg.dataset_dir, season_id)
        existing_by_id = {e["eventId"]: e for e in (existing or {}).get("events", [])}

        event_objs: list[dict] = []
        current_ids: set[str] = set()
        rebuilt = reused = 0
        reverse_grid = season_id in cfg.reverse_grid_seasons
        for ev in current_events:
            current_ids.add(ev.event_id)
            sig = ds.event_signature(ev, fingerprint)
            old = existing_by_id.get(ev.event_id)
            if not rebuild and old is not None and old.get("signature") == sig:
                event_objs.append(old)
                reused += 1
            else:
                event_objs.append(ds.build_event(ev, fingerprint, scan.dropped, reverse_grid))
                rebuilt += 1

        if not rebuild:
            # Ingest never deletes: keep on-disk events with no current inbox files.
            for eid, old in existing_by_id.items():
                if eid not in current_ids:
                    event_objs.append(old)

        if not event_objs and existing is None:
            continue

        total_events += len(event_objs)
        season_data = ds.assemble_season(
            season_id, event_objs, scan.unprocessed,
            cfg.season_classes.get(season_id), warn=lambda m: print(f"  {m}"),
            race_notes=cfg.race_notes.get(season_id),
        )
        verb = "would write" if dry_run else "wrote"
        for e in season_data["events"]:
            races = len(e.get("races", {}))
            quals = len(e.get("qualifying", {}))
            print(f"  [{season_id}] {e['venueOrder']}. {e['venue']} ({e['date']}) — "
                  f"{quals} qual, {races} race(s)")

        classes = season_data.get("classes")
        if classes:
            tally = {name: 0 for name in classes["order"]}
            for name in classes["drivers"].values():
                tally[name] = tally.get(name, 0) + 1
            breakdown = ", ".join(f"{name} {n}" for name, n in tally.items())
            print(f"  [{season_id}] {classes['championship']} championship — {breakdown}")

        if not dry_run:
            wrote = ds.write_json_if_changed(ds.season_path(cfg.dataset_dir, season_id), season_data)
            any_written = any_written or wrote
            status = "updated" if wrote else "unchanged"
            print(f"  [{season_id}] {status}: {rebuilt} rebuilt, {reused} reused")
        else:
            print(f"  [{season_id}] {verb}: {rebuilt} to build, {reused} unchanged")

    if not dry_run:
        ds.sync_schema_doc(cfg.dataset_dir)
        index = ds.build_index(cfg.dataset_dir)
        idx_written = ds.write_json_if_changed(cfg.dataset_dir / "index.json", index)
        any_written = any_written or idx_written
        print(f"Index: {'updated' if idx_written else 'unchanged'} "
              f"({len(index['seasons'])} season(s), {total_events} event(s))")

        if not no_publish and cfg.publish_destinations:
            written = ds.publish(cfg.dataset_dir, cfg.publish_destinations)
            for dest in written:
                print(f"Published -> {dest}")
    else:
        print(f"Dry run complete: {total_events} event(s) across {len(season_ids)} season(s).")


def _run_publish(config_path: Path | None) -> None:
    cfg = _load_config(config_path)
    if not cfg.dataset_dir.exists():
        print(f"Error: dataset dir {cfg.dataset_dir} does not exist. Run ingest first.", file=sys.stderr)
        sys.exit(1)
    if not cfg.publish_destinations:
        print("No publishDestinations configured in config.json.", file=sys.stderr)
        sys.exit(1)
    written = ds.publish(cfg.dataset_dir, cfg.publish_destinations)
    for dest in written:
        print(f"Published -> {dest}")
    if not written:
        print("Nothing published (all destinations were skipped).")


def _run_roster(config_path: Path | None, output: Path | None) -> None:
    """Collect every driver GUID and the display names it has used.

    This is the starting point for filling in config.json "driverNames"
    (GUID -> canonical league name). Existing mappings are shown/pre-filled so
    re-running only surfaces the people still needing a name.
    """
    import collections
    import json as _json
    from .inbox import parse_filename_timestamp

    cfg = _load_config(config_path)
    seen: dict[str, collections.Counter] = collections.defaultdict(collections.Counter)
    seasons: dict[str, set] = collections.defaultdict(set)

    for folder in _season_dirs(cfg.inbox_dir):
        for f in sorted(folder.glob("*.json")):
            try:
                data = _json.loads(f.read_text(encoding="utf-8"))
            except (ValueError, OSError):
                continue
            if not isinstance(data, dict):
                continue
            for coll, name_key, guid_key in (
                ("Cars", None, None), ("Laps", "DriverName", "DriverGuid"),
                ("Result", "DriverName", "DriverGuid"),
            ):
                for entry in (data.get(coll) or []):
                    if coll == "Cars":
                        drv = entry.get("Driver") or {}
                        name, guid = drv.get("Name", ""), drv.get("Guid", "")
                    else:
                        name, guid = entry.get(name_key, ""), entry.get(guid_key, "")
                    guid = str(guid).strip()
                    name = str(name).strip()
                    if guid and name:
                        seen[guid][name] += 1
                        seasons[guid].add(folder.name)

    # a guest account is a different person most nights: never a driverNames entry
    guests = set(cfg.shared_guids) | set(cfg.guest_slot_names)
    rows = []
    for guid, names in seen.items():
        primary = names.most_common(1)[0][0]
        row = {
            "guid": guid,
            "canonicalName": cfg.driver_names.get(guid, ""),
            "namesSeen": [n for n, _ in names.most_common()],
            "suggested": primary,
            "seasons": sorted(seasons[guid], key=_season_sort_key),
        }
        if guid in guests:
            row["guestAccount"] = True
        rows.append(row)
    rows.sort(key=lambda r: (r["canonicalName"] == "", r.get("guestAccount", False),
                             -sum(seen[r["guid"]].values())))

    mapped = sum(1 for r in rows if r["canonicalName"])
    guest = sum(1 for r in rows if not r["canonicalName"] and r.get("guestAccount"))
    print(f"{len(rows)} distinct driver GUIDs — {mapped} already mapped, {guest} guest account(s), "
          f"{len(rows) - mapped - guest} unmapped.")

    if output is None:
        for r in rows:
            status = r["canonicalName"] or ("(guest account)" if r.get("guestAccount") else "(unmapped)")
            alt = "" if len(r["namesSeen"]) == 1 else f"  aka {r['namesSeen'][1:]}"
            print(f"  {r['guid']}  {status:20} <- {r['suggested']}{alt}")
        print('\nRe-run with `-o driver_roster.json` to write an editable template, '
              'then paste GUID -> name pairs into config.json "driverNames".')
        return

    template = {
        "_help": "Fill canonicalName for each driver, then copy the guid->name "
                 "pairs into config.json \"driverNames\". Re-run ingest afterwards.",
        "drivers": rows,
    }
    output.write_text(_json.dumps(template, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"Wrote {output} ({len(rows)} drivers).")


def _run_recap(config_path: Path | None, *, season: str | None, round_no: int | None,
               driver: str | None, out: Path | None, midfield_only: bool,
               all_rounds: bool, short: bool = False) -> None:
    from . import career, recap

    cfg = _load_config(config_path)
    if not (cfg.dataset_dir / "seasons").exists():
        print(f"Error: no dataset at {cfg.dataset_dir}. Run ingest first.", file=sys.stderr)
        sys.exit(1)
    out_dir = out if out is not None else (cfg.root / "recap")
    official_rows, official_note = career.load_official(cfg.insights_dir)
    if official_rows is not None:
        print(f"[RECAP] Career milestones from {official_note}")
    races_per_round = career.races_per_round(cfg.insights_dir)
    known_names = (set(cfg.driver_names.values()) | set(cfg.driver_aliases.values())
                   | {n for slot in cfg.guest_slot_names.values() for n in slot.values()})

    try:
        if all_rounds:
            sid, rounds = recap.list_rounds(cfg.dataset_dir, season)
            targets: list[tuple[str | None, int | None]] = [(sid, r) for r in rounds]
        else:
            targets = [(season, round_no)]
        for tgt_season, tgt_round in targets:
            info = recap.generate(cfg.dataset_dir, out_dir, season=tgt_season,
                                  round_no=tgt_round, only_driver=driver,
                                  midfield_only=midfield_only,
                                  reverse_grid_seasons=cfg.reverse_grid_seasons,
                                  official_rows=official_rows,
                                  official_note=official_note,
                                  known_names=known_names,
                                  short=short,
                                  races_per_round=races_per_round)
            print(f"[RECAP] {info['season']} · {info['venue']} ({info['date']}) — "
                  f"{info['drivers']} driver card(s), {info['milestones']} milestone(s), "
                  f"{info['battles']} battle(s)")
            for note in info["notes"]:
                print(f"  Note: {note}")
            for name, headline in info["summary"]:
                print(f"  {name:16} {headline}")
            print(f"Wrote -> {info['out']}")
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)


def _empty_scan():
    from .inbox import ScanResult
    return ScanResult(sessions=[], dropped=[], unprocessed=[])


if __name__ == "__main__":
    main()
