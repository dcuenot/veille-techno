import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from src.radio.journal import DONE_EVENT, play_journal, record_journal
from src.radio.slots import Slot


def _fake_convert(raw: Path) -> list[Path]:
    chunks = [raw.with_name(f"{raw.stem}.alexa-{i}.mp3") for i in (1, 2)]
    for c in chunks:
        c.write_bytes(b"mp3")
    return chunks


def test_record_journal_writes_a_manifest_with_uploaded_chunks(tmp_path: Path):
    run = MagicMock(return_value=MagicMock(returncode=0))
    upload = MagicMock(side_effect=lambda path, bucket, key: f"https://s3/{key}")
    cleanup = MagicMock()

    def fake_run(cmd, **kwargs):
        Path(cmd[-1]).write_bytes(b"raw")
        return run(cmd, **kwargs)

    manifest = record_journal(
        Slot("0730", 320), "2026-12-03",
        workdir=tmp_path / "work", manifests_dir=tmp_path / "radio", bucket="b",
        run=fake_run, convert=_fake_convert, upload=upload, cleanup=cleanup,
        duration_of=lambda p: 160.0,
    )

    data = json.loads(manifest.read_text())
    assert manifest.name == "2026-12-03_0730.json"
    assert data["name"] == "2026-12-03_0730"
    assert [c["url"] for c in data["chunks"]] == [
        "https://s3/veille-techno/radio/2026-12-03_0730-1.mp3",
        "https://s3/veille-techno/radio/2026-12-03_0730-2.mp3",
    ]
    assert all(c["duration"] == 160.0 for c in data["chunks"])
    ffmpeg = run.call_args[0][0]
    assert ffmpeg[0] == "ffmpeg" and "320" in ffmpeg and "-map_metadata" in ffmpeg
    cleanup.assert_called_once()
    assert not list((tmp_path / "work").glob("*.mp3"))


def test_record_journal_removes_manifests_of_previous_days(tmp_path: Path):
    radio = tmp_path / "radio"
    radio.mkdir()
    (radio / "2026-12-02_0800.json").write_text("{}")

    def fake_run(cmd, **kwargs):
        Path(cmd[-1]).write_bytes(b"raw")
        return MagicMock(returncode=0)

    record_journal(
        Slot("0800", 700), "2026-12-03",
        workdir=tmp_path / "work", manifests_dir=radio, bucket="b",
        run=fake_run, convert=_fake_convert,
        upload=lambda path, bucket, key: key, cleanup=MagicMock(),
        duration_of=lambda p: 1.0,
    )

    assert sorted(p.name for p in radio.iterdir()) == ["2026-12-03_0800.json"]


def test_record_journal_raises_when_ffmpeg_fails(tmp_path: Path):
    with pytest.raises(RuntimeError):
        record_journal(
            Slot("0800", 700), "2026-12-03",
            workdir=tmp_path, manifests_dir=tmp_path / "radio", bucket="b",
            run=lambda cmd, **kw: MagicMock(returncode=1, stderr="boom"),
            convert=_fake_convert, upload=MagicMock(), cleanup=MagicMock(),
            duration_of=lambda p: 1.0,
        )


def _manifest(radio: Path, name: str, urls: list[str]) -> None:
    radio.mkdir(exist_ok=True)
    chunks = [{"url": u, "duration": 100.0} for u in urls]
    (radio / f"{name}.json").write_text(json.dumps({"name": name, "chunks": chunks}))


def test_play_journal_plays_latest_chunks_in_order_then_fires_done(tmp_path: Path):
    radio = tmp_path / "radio"
    _manifest(radio, "2026-12-03_0700", ["old"])
    _manifest(radio, "2026-12-03_0730", ["u1", "u2"])
    publisher = MagicMock()
    sleep = MagicMock()

    played = play_journal(radio, "2026-12-03", publisher, sleep=sleep)

    assert played == "2026-12-03_0730"
    assert [c.args[0] for c in publisher.play_tts.call_args_list] == [
        "<audio src='u1'/>",
        "<audio src='u2'/>",
    ]
    assert sleep.call_count == 2
    publisher.fire_event.assert_called_once_with(DONE_EVENT, {"journal": "2026-12-03_0730"})


def test_play_journal_without_recording_still_fires_done(tmp_path: Path):
    publisher = MagicMock()

    assert play_journal(tmp_path / "radio", "2026-12-03", publisher, sleep=MagicMock()) is None
    publisher.play_tts.assert_not_called()
    publisher.fire_event.assert_called_once_with(DONE_EVENT, {"journal": None})


def test_an_unreadable_bulletin_is_skipped_notified_and_done_still_fires(tmp_path: Path):
    radio = tmp_path / "radio"
    _manifest(radio, "2026-12-03_0730", ["u1"])
    (radio / "podcasts").mkdir()
    (radio / "podcasts" / "eco.json").write_text("{broken")
    publisher = MagicMock()

    (radio / "2026-12-03_0800.json").write_text("{broken")

    assert play_journal(radio, "2026-12-03", publisher, sleep=MagicMock(), sources=("eco", "franceinfo")) is None

    publisher.play_tts.assert_not_called()
    publisher.fire_event.assert_called_once_with(DONE_EVENT, {"journal": None})
    publisher.notify_failure.assert_called_once()


def test_a_refused_radio_playback_stops_notifies_and_fires_done(tmp_path: Path):
    radio = tmp_path / "radio"
    _manifest(radio, "2026-12-03_0730", ["u1", "u2"])
    publisher = MagicMock()
    publisher.play_tts.return_value = False
    sleep = MagicMock()

    play_journal(radio, "2026-12-03", publisher, sleep=sleep)

    publisher.play_tts.assert_called_once()
    sleep.assert_not_called()
    publisher.fire_event.assert_called_once()
    publisher.notify_failure.assert_called_once()


def test_done_fires_even_when_playback_blows_up(tmp_path: Path):
    radio = tmp_path / "radio"
    _manifest(radio, "2026-12-03_0730", ["u1"])
    publisher = MagicMock()
    publisher.play_tts.side_effect = RuntimeError("boom")

    with pytest.raises(RuntimeError):
        play_journal(radio, "2026-12-03", publisher, sleep=MagicMock())

    publisher.fire_event.assert_called_once()
