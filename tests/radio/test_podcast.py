import json
from datetime import datetime
from pathlib import Path
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

import pytest

from src.radio.journal import DONE_EVENT, play_journal
from src.radio.podcast import SOURCES, Episode, pick_episode, record_podcast

PARIS = ZoneInfo("Europe/Paris")


def _at(day: int, hour: int) -> datetime:
    return datetime(2026, 12, day, hour, tzinfo=PARIS)


def test_eco_takes_the_newest_episode_of_today_only():
    episodes = [Episode(_at(9, 16), "yesterday"), Episode(_at(10, 6), "early"), Episode(_at(10, 8), "late")]
    assert pick_episode(episodes, _at(10, 9), SOURCES["eco"].max_age).url == "late"
    assert pick_episode(episodes[:1], _at(10, 7), SOURCES["eco"].max_age) is None


def test_sport_accepts_the_episode_of_the_day_before():
    saturday = [Episode(_at(5, 9), "sat")]
    assert pick_episode(saturday, _at(6, 8), SOURCES["sport"].max_age).url == "sat"
    assert pick_episode(saturday, _at(7, 8), SOURCES["sport"].max_age) is None


def test_future_episodes_are_ignored():
    assert pick_episode([Episode(_at(10, 16), "x")], _at(10, 8), SOURCES["eco"].max_age) is None


def _record(tmp_path: Path, episodes, upload=None):
    def convert(raw: Path) -> list[Path]:
        chunk = raw.with_name(f"{raw.stem}.alexa-1.mp3")
        chunk.write_bytes(b"mp3")
        return [chunk]

    return record_podcast(
        "eco", _at(10, 9), workdir=tmp_path / "work", manifests_dir=tmp_path / "radio", bucket="b",
        episodes_of=lambda feed: episodes,
        download=lambda url, path: path.write_bytes(b"raw"),
        convert=convert,
        upload=upload or (lambda path, bucket, key: f"https://s3/{key}"),
        duration_of=lambda p: 150.0,
    )


def test_record_podcast_writes_a_manifest_once_per_episode(tmp_path: Path):
    upload = MagicMock(return_value="https://s3/x")
    manifest = _record(tmp_path, [Episode(_at(10, 8), "ep")], upload)
    data = json.loads(manifest.read_text())
    assert manifest == tmp_path / "radio" / "podcasts" / "eco.json"
    assert (data["day"], data["episode"]) == ("2026-12-10", "ep")
    uploads = upload.call_count
    _record(tmp_path, [Episode(_at(10, 8), "ep")], upload)
    assert upload.call_count == uploads
    assert not list((tmp_path / "work").glob("*.mp3"))


def test_record_podcast_without_episode_returns_none(tmp_path: Path):
    assert _record(tmp_path, []) is None


def test_unknown_source_is_rejected(tmp_path: Path):
    with pytest.raises(KeyError):
        record_podcast("meteo", _at(10, 9), workdir=tmp_path, manifests_dir=tmp_path, bucket="b")


def test_play_chains_sources_and_fires_done_once(tmp_path: Path):
    radio = tmp_path / "radio"
    (radio / "podcasts").mkdir(parents=True)
    def chunk(url):
        return [{"url": url, "duration": 1.0}]

    (radio / "2026-12-10_0800.json").write_text(json.dumps({"chunks": chunk("info")}))
    (radio / "podcasts" / "eco.json").write_text(json.dumps({"day": "2026-12-10", "chunks": chunk("eco")}))
    (radio / "podcasts" / "sport.json").write_text(json.dumps({"day": "2026-12-06", "chunks": chunk("old")}))
    publisher = MagicMock()

    play_journal(radio, "2026-12-10", publisher, sleep=MagicMock(), sources=("franceinfo", "eco", "sport"))

    assert [c.args[0] for c in publisher.play_tts.call_args_list] == ["<audio src='info'/>", "<audio src='eco'/>"]
    publisher.fire_event.assert_called_once_with(DONE_EVENT, {"journal": "2026-12-10_0800"})
