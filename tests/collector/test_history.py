from datetime import date, datetime, timedelta, timezone

from src.collector.base import Article
from src.collector.history import drop_told, remember_told, silent_sources

DAY = date(2026, 12, 10)


def article(title: str, url: str, summary: str = "") -> Article:
    return Article(title=title, source="s", url=url, published_at=datetime.now(timezone.utc), summary=summary)


def test_a_story_told_yesterday_is_dropped_even_from_another_source(tmp_path):
    path = tmp_path / "told.json"
    remember_told([article("Une grande annonce sur Python", "u1")], path, DAY)

    fresh = [article("Autre chose entierement", "u2"), article("Une grande annonce sur Python", "u3"),
             article("Titre change", "u1")]

    assert [a.url for a in drop_told(fresh, path, DAY + timedelta(days=1))] == ["u2"]


def test_preparing_again_the_same_day_keeps_the_same_choice(tmp_path):
    path = tmp_path / "told.json"
    remember_told([article("A", "u1")], path, DAY)

    assert len(drop_told([article("A", "u1")], path, DAY)) == 1


def test_old_stories_are_forgotten_and_a_broken_file_is_ignored(tmp_path):
    path = tmp_path / "told.json"
    remember_told([article("Ancienne nouvelle du monde", "u1")], path, DAY)
    remember_told([], path, DAY + timedelta(days=5))
    assert len(drop_told([article("x", "u1")], path, DAY + timedelta(days=6))) == 1

    path.write_text("{broken")
    assert len(drop_told([article("x", "u1")], path, DAY)) == 1


def test_a_source_is_reported_after_a_week_of_silence_then_weekly(tmp_path):
    path = tmp_path / "sources.json"
    reports = {n: silent_sources({"dead": 0, "alive": 3}, path, DAY + timedelta(days=n)) for n in range(15)}

    assert {n: names for n, names in reports.items() if names} == {7: ["dead"], 14: ["dead"]}


def test_the_next_item_of_a_series_is_not_taken_for_the_same_story(tmp_path):
    path = tmp_path / "told.json"
    remember_told([article("Trending: microsoft/markitdown", "u1")], path, DAY)

    fresh = [article("Trending: microsoft/markdown", "u2")]

    assert drop_told(fresh, path, DAY + timedelta(days=1)) == fresh


def test_entries_of_the_wrong_shape_are_ignored(tmp_path):
    path = tmp_path / "told.json"
    path.write_text("[{}, 3]")

    assert len(drop_told([article("x", "u1")], path, DAY)) == 1
