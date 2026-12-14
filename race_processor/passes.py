"""Was a change of running order a pass on merit?

One rule, shared by the dataset (every overtake carries a ``clean`` flag) and
the recap, so the portal, insights, the analysis tool and the recap all count
the same passes.

The raw overtakes are every change of running order between two laps, so a car
that crashed, spun or got hit "was passed" by everyone behind it: at S26a's
first round seven drivers were credited with passing Walnut on the lap he lost
50s after contact, two of them the cars he'd touched; and five with passing Lee
on the lap 1 he lost 21s in a pile-up. Across every season only about one raw
overtake in five passes this rule.

A pass is clean when:
- the passed car's lap was close to its own best lap of the race (it wasn't
  crashing, spinning or being hit),
- the two cars never touched in that race (contacts carry no lap number, so
  any contact between the pair rules them out: strict, it undercounts a little),
- and, on lap 1, the grid came from qualifying. Other grids are inferred: the
  processor assumes every second race of a reverse-grid season is reversed,
  and S26a's race 2 plainly wasn't (Josie, "P22", led after lap 1).
"""

from __future__ import annotations

from typing import Any, Optional

# Pace against the car's own best lap of the race. Racing laps sit within 1-3%
# of it, even in a train; an opening lap from a standing start runs ~10% slow
# (14% at the 75th percentile of qualifying-grid races). Past these, trouble.
INCIDENT = 1.06
OPENING_INCIDENT = 1.18
TRUSTED_GRIDS = ("qualifying", "provided")


class PassCheck:
    """Judges the overtakes of one race. Takes a dataset race dict and reads
    only its ``laps``, ``contacts`` and ``gridSource``."""

    def __init__(self, race: dict[str, Any]):
        self.laps = race.get("laps") or {}
        self.touched = {frozenset((c.get("driver1"), c.get("driver2")))
                        for c in race.get("contacts") or []}
        self.trusted_start = race.get("gridSource") in TRUSTED_GRIDS
        # best racing lap (start lap excluded), only for cars with a full,
        # gap-free lap list: anything less can't be judged
        self.best = {d: min(t[1:]) for d, t in self.laps.items() if len(t) >= 3 and all(t)}

    def clean(self, driver: Optional[str], passed: Optional[str], lap: int) -> bool:
        t = self.laps.get(passed) or []
        if not driver or not passed or lap < 1 or lap > len(t) or passed not in self.best:
            return False
        if frozenset((driver, passed)) in self.touched:
            return False
        if lap == 1 and not self.trusted_start:
            return False
        return t[lap - 1] <= self.best[passed] * (OPENING_INCIDENT if lap == 1 else INCIDENT)
