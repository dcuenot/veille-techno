import json
from datetime import datetime
from unittest.mock import patch

import pytest

from src.commands.common import PARIS
from src.commands.play import NO_BRIEFING_SPEECH_S, PART_GAP_S, play_briefing

URLS = ["https://b.example/briefing-1.mp3", "https://b.example/briefing-2.mp3"]


def _play(make_settings, tmp_path, day=None, accepted=True, manifest=None):
    """Run play_briefing against a manifest; return the publisher mock and the sleeps."""
    day = day or datetime.now(PARIS).date().isoformat()
    ha_dir = tmp_path / "ha"
    ha_dir.mkdir(parents=True)
    if manifest is None:
        manifest = json.dumps({"day": day, "duration": 600, "urls": URLS})
    if manifest:
        (ha_dir / "latest_briefing.json").write_text(manifest, encoding="utf-8")
    with patch("src.commands.play.load_config", return_value=make_settings()), \
            patch("src.commands.play.ha_publisher") as publisher_cls, \
            patch("src.commands.play.time.sleep") as sleep:
        publisher = publisher_cls.return_value
        publisher.play_tts.return_value = accepted
        play_briefing(config_path=tmp_path / "settings.yaml", entities=("media_player.echo_1",))
    return publisher, sleep


def test_play_sends_every_chunk_waits_and_fires_the_event(make_settings, tmp_path):
    publisher, sleep = _play(make_settings, tmp_path)

    assert [c.args[0] for c in publisher.play_tts.call_args_list] == [f"<audio src='{u}'/>" for u in URLS]
    sleep.assert_called_once_with(600 + PART_GAP_S)
    publisher.fire_event.assert_called_once_with("veille_techno_play_done", {"chunks": 2, "ok": True})
    publisher.notify_failure.assert_not_called()


def test_each_part_is_sent_once_the_previous_one_is_over(make_settings, tmp_path):
    manifest = json.dumps({
        "day": datetime.now(PARIS).date().isoformat(), "duration": 390, "urls": URLS, "durations": [168, 222],
    })

    publisher, sleep = _play(make_settings, tmp_path, manifest=manifest)

    assert publisher.play_tts.call_count == 2
    assert [c.args[0] for c in sleep.call_args_list] == [168 + PART_GAP_S, 222 + PART_GAP_S]


@pytest.mark.parametrize("kwargs", [
    {"day": "2026-01-01"},       # yesterday's briefing is never replayed
    {"manifest": ""},            # nothing prepared
    {"manifest": "{broken"},
])
def test_play_without_a_briefing_of_the_day_says_so_and_does_not_wait(make_settings, tmp_path, kwargs):
    publisher, sleep = _play(make_settings, tmp_path, **kwargs)

    publisher.play_tts.assert_called_once_with("Pas de briefing ce matin.")
    publisher.notify_failure.assert_called_once()
    sleep.assert_called_once_with(NO_BRIEFING_SPEECH_S)  # the sentence, not a briefing
    publisher.fire_event.assert_called_once_with("veille_techno_play_done", {"chunks": 0, "ok": False})


def test_a_refused_playback_is_notified_and_ends_at_once(make_settings, tmp_path):
    publisher, sleep = _play(make_settings, tmp_path, accepted=False)

    publisher.play_tts.assert_called_once()
    publisher.notify_failure.assert_called_once()
    sleep.assert_not_called()
    publisher.fire_event.assert_called_once_with("veille_techno_play_done", {"chunks": 0, "ok": False})


@patch("src.commands.play.ha_publisher")
@patch("src.commands.play.load_config")
def test_play_briefing_without_entities_aborts(mock_load_config, mock_publisher_cls, tmp_path, make_settings):
    mock_load_config.return_value = make_settings()

    play_briefing(config_path=tmp_path / "settings.yaml")

    mock_publisher_cls.assert_not_called()


def test_the_next_part_is_sent_only_after_the_wait_for_the_previous_one(make_settings, tmp_path):
    manifest = json.dumps({
        "day": datetime.now(PARIS).date().isoformat(), "duration": 390, "urls": URLS, "durations": [168, 222],
    })
    (tmp_path / "ha").mkdir()
    (tmp_path / "ha" / "latest_briefing.json").write_text(manifest, encoding="utf-8")
    order: list[str] = []
    with patch("src.commands.play.load_config", return_value=make_settings()), \
            patch("src.commands.play.ha_publisher") as publisher_cls, \
            patch("src.commands.play.time.sleep", side_effect=lambda s: order.append("wait")):
        publisher_cls.return_value.play_tts.side_effect = lambda _: order.append("send") or True
        play_briefing(config_path=tmp_path / "settings.yaml", entities=("media_player.echo_1",))

    assert order == ["send", "wait", "send", "wait"]
