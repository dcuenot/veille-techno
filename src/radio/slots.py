"""Journal slots of the franceinfo morning show (pure logic, no I/O).

Measured on two mornings (2026-12-02/03): the journal on the hour runs from
HH:00:00-HH:00:52 to at most HH:11:08 (9-10 min); the journal on the half hour
runs from HH:29:55-HH:30:14 to at most HH:34:46 (about 4 min). Recording starts
about 10 s before the slot and keeps a margin at the end, so the journal is
never cut; at worst a minute of weather or jingle is kept.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

HOUR_JOURNAL_S = 700  # HH:59:50 -> HH:11:30
HALF_HOUR_JOURNAL_S = 320  # HH:29:50 -> HH:35:10
TOLERANCE = timedelta(seconds=60)


@dataclass(frozen=True)
class Slot:
    name: str  # "0800"
    duration_s: int


def slot_for(now: datetime) -> Slot | None:
    """Return the journal starting within a minute of `now`, if any."""
    floor = now.replace(minute=(now.minute // 30) * 30, second=0, microsecond=0)
    for start in (floor, floor + timedelta(minutes=30)):
        if abs(now - start) <= TOLERANCE:
            duration = HOUR_JOURNAL_S if start.minute == 0 else HALF_HOUR_JOURNAL_S
            return Slot(name=start.strftime("%H%M"), duration_s=duration)
    return None


def pick_latest(names: list[str], day: str) -> str | None:
    """Most recent recording of `day` among names like '2026-12-03_0730'."""
    of_day = sorted(n for n in names if n.startswith(f"{day}_"))
    return of_day[-1] if of_day else None
