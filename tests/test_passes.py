"""The clean-pass rule (passes.py), and the `clean` flag it puts on every
overtake in the dataset."""

from race_processor import recap
from race_processor.passes import PassCheck
from race_processor.processor import process_race

from .fixtures import RACE_RESULT


def _race(grid_source="qualifying", contacts=()):
    return {
        "gridSource": grid_source,
        "laps": {
            "A": [100_000, 90_000, 90_000, 90_000],
            "B": [101_000, 91_000, 91_000, 91_000],
            "C": [102_000, 91_000, 140_000, 91_000],   # spun on lap 3
            "D": [103_000, 92_000, 92_000],
            "E": [104_000, 92_000],                   # too few laps to judge
        },
        "contacts": [{"driver1": a, "driver2": b} for a, b in contacts],
    }


def test_a_pass_on_a_car_at_racing_pace_is_clean():
    assert PassCheck(_race()).clean("A", "B", 2)


def test_passing_a_car_that_spun_is_not_a_pass():
    check = PassCheck(_race())
    assert not check.clean("A", "C", 3)     # C lost 49s that lap
    assert check.clean("A", "C", 4)         # back up to speed: a real pass


def test_cars_that_touched_are_never_credited_with_passing_each_other():
    check = PassCheck(_race(contacts=[("B", "A")]))
    assert not check.clean("A", "B", 2)
    assert not check.clean("B", "A", 3)
    assert check.clean("A", "D", 2)         # untouched pair still counts


def test_lap_one_counts_only_off_a_qualifying_grid():
    assert PassCheck(_race("qualifying")).clean("A", "B", 1)
    assert PassCheck(_race("provided")).clean("A", "B", 1)
    assert not PassCheck(_race("reversed-previous")).clean("A", "B", 1)
    assert not PassCheck(_race("first-lap-inferred")).clean("A", "B", 1)
    assert PassCheck(_race("reversed-previous")).clean("A", "B", 2)   # later laps unaffected


def test_a_car_that_cannot_be_judged_is_never_passed_cleanly():
    check = PassCheck(_race())
    assert not check.clean("A", "E", 2)     # under 3 laps: no best racing lap
    assert not check.clean("A", "Z", 2)     # unknown car
    assert not check.clean(None, "B", 2)
    assert not check.clean("A", "B", 9)     # lap out of range


def test_every_dataset_overtake_carries_the_flag():
    # started in reverse of the finishing order, so lap 1 has launch passes
    race = process_race(RACE_RESULT, grid=["Lee", "Toby", "Josie"])
    assert race["overtakes"], "fixture should produce overtakes"
    assert all(isinstance(o["clean"], bool) for o in race["overtakes"])
    check = PassCheck(race)
    assert all(o["clean"] == check.clean(o["driver"], o["passed"], o["lap"]) for o in race["overtakes"])


def test_the_recap_uses_the_same_rule():
    assert recap._PassCheck is PassCheck
