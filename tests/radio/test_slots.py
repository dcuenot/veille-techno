from datetime import datetime

import pytest

from src.radio.slots import Slot, pick_latest, slot_for


@pytest.mark.parametrize(
    ("now", "name", "duration"),
    [
        (datetime(2026, 12, 3, 7, 59, 50), "0800", 700),
        (datetime(2026, 12, 3, 8, 0, 20), "0800", 700),
        (datetime(2026, 12, 3, 7, 29, 50), "0730", 320),
        (datetime(2026, 12, 3, 5, 59, 50), "0600", 700),
        (datetime(2026, 12, 3, 23, 59, 50), "0000", 700),
    ],
)
def test_slot_for_rounds_to_the_journal_about_to_start(now, name, duration):
    assert slot_for(now) == Slot(name=name, duration_s=duration)


@pytest.mark.parametrize(
    "now",
    [datetime(2026, 12, 3, 8, 5, 0), datetime(2026, 12, 3, 7, 45, 0)],
)
def test_slot_for_refuses_times_far_from_a_journal(now):
    assert slot_for(now) is None


def test_pick_latest_returns_most_recent_journal_of_the_day():
    names = ["2026-12-03_0700", "2026-12-03_0730", "2026-12-02_0900", "2026-12-03_0630"]
    assert pick_latest(names, "2026-12-03") == "2026-12-03_0730"


def test_pick_latest_ignores_other_days():
    assert pick_latest(["2026-12-02_0800"], "2026-12-03") is None


def test_pick_latest_handles_empty_list():
    assert pick_latest([], "2026-12-03") is None
