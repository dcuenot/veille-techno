import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from src.audio.voxtral import VoxtralUnavailable
from src.config import LoggingConfig, Secrets, SourceConfig
from src.editor.briefing import BriefingSegment
from src.orchestrator import (
    NO_BRIEFING_SPEECH_S,
    PARIS,
    _build_sources,
    _setup_logging,
    _told,
    collect_all,
    play_briefing,
    radio_record,
    run_dry_run,
    run_pipeline,
    synthesize_briefing,
)
from src.radio.slots import Slot


@patch("src.orchestrator._get_mp3_duration", return_value=120.0)
@patch("src.orchestrator.cleanup_s3")
@patch("src.orchestrator.upload_to_s3")
@patch("src.orchestrator.convert_for_alexa")
@patch("src.orchestrator.PollyTTS")
@patch("src.orchestrator.HomeAssistantPublisher")
@patch("src.orchestrator.generate_briefing")
@patch("src.orchestrator.build_ssml")
@patch("src.orchestrator.fetch_weather")
@patch("src.orchestrator.collect_all")
@patch("src.orchestrator.load_config")
def test_pipeline_runs_end_to_end(
    mock_load_config, mock_collect, mock_weather, mock_ssml,
    mock_briefing, mock_publisher_cls, mock_polly_cls,
    mock_convert, mock_upload, mock_cleanup_s3, mock_duration, tmp_path, make_settings,
):
    from src.collector.base import Article
    from src.editor.briefing import BriefingSegment
    from src.weather.forecast import WeatherData

    mock_load_config.return_value = make_settings()
    mock_collect.side_effect = lambda sources, counts: collect(sources, counts)
    mock_collect.articles = [
        Article(title=f"Article {i}", source="Test", url=f"https://example.com/{i}",
                published_at=datetime(2026, 3, 12, tzinfo=timezone.utc), summary="Summary")
        for i in range(10)
    ]
    mock_weather.return_value = WeatherData(
        city="Test", description="clair", temp_current=12.0, temp_min=8.0, temp_max=16.0
    )
    mock_briefing.return_value = [
        BriefingSegment(type="intro", text="Bonjour."),
        BriefingSegment(type="news", text="Une nouvelle.", article=2),
        BriefingSegment(type="outro", text="A demain."),
    ]
    # an earlier day told the first article; one source has been silent for long
    ha_dir = tmp_path / "ha"
    ha_dir.mkdir(parents=True)
    (ha_dir / "told_articles.json").write_text(json.dumps(
        [{"day": "2000-01-01", "url": "https://example.com/0", "headline": "Article 0"}]
    ))
    (ha_dir / "sources_state.json").write_text(json.dumps({"Muette": {"since": "2000-01-01"}}))

    def collect(sources, counts):
        counts["Muette"] = 0
        return mock_collect.articles

    mock_ssml.return_value = "<speak>Bonjour. A demain.</speak>"
    mock_polly = MagicMock()
    mock_polly_cls.return_value = mock_polly
    mock_polly.synthesize.return_value = tmp_path / "test.mp3"
    mock_convert.return_value = [tmp_path / "test.alexa-1.mp3", tmp_path / "test.alexa-2.mp3"]
    mock_upload.side_effect = [
        "https://test-bucket.s3.us-east-2.amazonaws.com/veille-techno/test.alexa-1.mp3",
        "https://test-bucket.s3.us-east-2.amazonaws.com/veille-techno/test.alexa-2.mp3",
    ]
    mock_publisher = MagicMock()
    mock_publisher_cls.return_value = mock_publisher

    run_pipeline(config_path=tmp_path / "settings.yaml")

    mock_collect.assert_called_once()
    mock_weather.assert_called_once()
    mock_briefing.assert_called_once()
    mock_ssml.assert_called_once()
    mock_polly.synthesize.assert_called_once()
    mock_convert.assert_called_once()
    assert mock_upload.call_count == 2
    manifest = json.loads((tmp_path / "ha" / "latest_briefing.json").read_text(encoding="utf-8"))
    assert manifest["day"] == datetime.now(PARIS).date().isoformat()
    assert manifest["duration"] == 240
    assert [url[-11:] for url in manifest["urls"]] == ["alexa-1.mp3", "alexa-2.mp3"]

    given = mock_briefing.call_args.kwargs["articles"]
    assert [a.url[-1] for a in given] == [str(i) for i in range(1, 10)]
    told = json.loads((ha_dir / "told_articles.json").read_text())
    assert [e["url"] for e in told] == ["https://example.com/2"]
    assert "Muette" in mock_publisher.notify_failure.call_args.args[0]


@patch("src.orchestrator.HomeAssistantPublisher")
@patch("src.orchestrator.collect_all")
@patch("src.orchestrator.load_config")
def test_pipeline_aborts_when_not_enough_articles(
    mock_load_config, mock_collect, mock_publisher_cls, tmp_path, make_settings,
):
    mock_load_config.return_value = make_settings()
    mock_collect.return_value = [MagicMock() for _ in range(3)]
    mock_publisher = MagicMock()
    mock_publisher_cls.return_value = mock_publisher

    run_pipeline(config_path=tmp_path / "settings.yaml")

    mock_publisher.notify_failure.assert_called_once()


@patch("src.orchestrator.HomeAssistantPublisher")
@patch("src.orchestrator.generate_briefing")
@patch("src.orchestrator.fetch_weather")
@patch("src.orchestrator.collect_all")
@patch("src.orchestrator.load_config")
def test_pipeline_handles_exception_and_notifies(
    mock_load_config, mock_collect, mock_weather, mock_generate,
    mock_publisher_cls, tmp_path, make_settings,
):
    mock_load_config.return_value = make_settings()
    mock_collect.return_value = [MagicMock() for _ in range(10)]
    mock_weather.return_value = None  # weather unavailable
    mock_generate.side_effect = RuntimeError("API error")
    mock_publisher = MagicMock()
    mock_publisher_cls.return_value = mock_publisher

    run_pipeline(config_path=tmp_path / "settings.yaml")

    mock_publisher.notify_failure.assert_called_once()
    call_args = mock_publisher.notify_failure.call_args[0][0]
    assert "API error" in call_args


@patch("src.orchestrator.fetch_weather")
@patch("src.orchestrator.load_config")
def test_dry_run_reports_missing_keys(mock_load_config, mock_weather, tmp_path, make_settings, caplog):
    caplog.set_level("INFO")
    mock_load_config.return_value = make_settings(secrets=Secrets())
    mock_weather.return_value = None  # weather fails

    run_dry_run(config_path=tmp_path / "settings.yaml")

    for expected in ("ANTHROPIC_API_KEY not set", "OWM_API_KEY not set", "HA_TOKEN not set", "Weather API failed"):
        assert expected in caplog.text
    assert "Dry run FAILED" in caplog.text


@patch("src.orchestrator.fetch_weather")
@patch("src.orchestrator.load_config")
def test_dry_run_all_ok(mock_load_config, mock_weather, tmp_path, make_settings, caplog):
    caplog.set_level("INFO")
    from src.weather.forecast import WeatherData
    mock_load_config.return_value = make_settings(
        secrets=Secrets(anthropic_api_key="key", owm_api_key="key", ha_token="key")
    )
    mock_weather.return_value = WeatherData(
        city="Test", description="clair", temp_current=12.0, temp_min=8.0, temp_max=16.0
    )

    run_dry_run(config_path=tmp_path / "settings.yaml")

    assert "Dry run OK" in caplog.text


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
    with patch("src.orchestrator.load_config", return_value=make_settings()), \
            patch("src.orchestrator.HomeAssistantPublisher") as publisher_cls, \
            patch("src.orchestrator.time.sleep") as sleep:
        publisher = publisher_cls.return_value
        publisher.play_tts.return_value = accepted
        play_briefing(config_path=tmp_path / "settings.yaml", entities=("media_player.echo_1",))
    return publisher, sleep


def test_play_sends_every_chunk_waits_and_fires_the_event(make_settings, tmp_path):
    publisher, sleep = _play(make_settings, tmp_path)

    assert [c.args[0] for c in publisher.play_tts.call_args_list] == [f"<audio src='{u}'/>" for u in URLS]
    sleep.assert_called_once_with(600)
    publisher.fire_event.assert_called_once_with("veille_techno_play_done", {"chunks": 2, "ok": True})
    publisher.notify_failure.assert_not_called()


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


def test_a_record_command_outside_a_slot_is_notified(make_settings, tmp_path):
    with patch("src.orchestrator.load_config", return_value=make_settings()), \
            patch("src.orchestrator.HomeAssistantPublisher") as publisher_cls, \
            patch("src.orchestrator.slot_for", return_value=None):
        radio_record(tmp_path / "settings.yaml")

    publisher_cls.return_value.notify_failure.assert_called_once()


def test_a_refused_playback_is_notified_and_ends_at_once(make_settings, tmp_path):
    publisher, sleep = _play(make_settings, tmp_path, accepted=False)

    publisher.play_tts.assert_called_once()
    publisher.notify_failure.assert_called_once()
    sleep.assert_not_called()
    publisher.fire_event.assert_called_once_with("veille_techno_play_done", {"chunks": 0, "ok": False})


@patch("src.orchestrator.HomeAssistantPublisher")
@patch("src.orchestrator.load_config")
def test_play_briefing_without_entities_aborts(mock_load_config, mock_publisher_cls, tmp_path, make_settings):
    mock_load_config.return_value = make_settings()

    play_briefing(config_path=tmp_path / "settings.yaml")

    mock_publisher_cls.assert_not_called()


@pytest.mark.parametrize("source, recorder", [("franceinfo", "record_journal"), ("eco", "record_podcast")])
def test_a_failed_recording_is_notified(make_settings, tmp_path, source, recorder):
    with patch("src.orchestrator.load_config", return_value=make_settings()), \
            patch("src.orchestrator.HomeAssistantPublisher") as publisher_cls, \
            patch("src.orchestrator.slot_for", return_value=Slot("0800", 700)), \
            patch(f"src.orchestrator.{recorder}", side_effect=RuntimeError("boom")):
        radio_record(tmp_path / "settings.yaml", source)

    publisher_cls.return_value.notify_failure.assert_called_once()


def test_collect_all_handles_source_failure():
    from unittest.mock import MagicMock
    bad_source = MagicMock()
    bad_source.name = "bad"
    bad_source.fetch.side_effect = RuntimeError("network error")
    good_source = MagicMock()
    good_source.name = "good"
    from datetime import datetime, timezone

    from src.collector.base import Article
    good_source.fetch.return_value = [
        Article(title="Art", source="good", url="https://example.com/1",
                published_at=datetime(2026, 3, 12, tzinfo=timezone.utc), summary="s"),
    ]
    result = collect_all([bad_source, good_source])
    assert len(result) == 1


def test_build_sources_all_types(tmp_path, make_settings):
    settings = make_settings(secrets=Secrets(), sources=(
            SourceConfig(name="RSS Feed", type="rss", category="general", url="https://example.com/feed"),
            SourceConfig(name="HN", type="hackernews", category="tech", url=""),
            SourceConfig(name="GH", type="github_trending", category="tech", url=""),
            SourceConfig(name="Unknown", type="unknown", category="general", url=""),
        ))
    sources = _build_sources(settings)
    # unknown type is skipped, 3 valid sources built
    assert len(sources) == 3


def _audio_settings(tmp_path, url):
    return MagicMock(audio=MagicMock(voice="Lea", output_dir=str(tmp_path),
                                     voxtral_url=url, voxtral_voice="fr_female"))


@patch("src.orchestrator.PollyTTS")
@patch("src.orchestrator.VoxtralTTS")
def test_briefing_uses_voxtral_when_configured(voxtral_cls, polly_cls, tmp_path):
    voxtral_cls.return_value.synthesize.return_value = tmp_path / "b.wav"
    path = synthesize_briefing(_audio_settings(tmp_path, "http://vps"), [], "<speak/>", "b", 600)
    assert path == tmp_path / "b.wav"
    polly_cls.assert_not_called()


@patch("src.orchestrator.PollyTTS")
@patch("src.orchestrator.VoxtralTTS")
def test_briefing_falls_back_to_polly(voxtral_cls, polly_cls, tmp_path):
    voxtral_cls.return_value.synthesize.side_effect = VoxtralUnavailable("down")
    polly_cls.return_value.synthesize.return_value = tmp_path / "b.mp3"
    path = synthesize_briefing(_audio_settings(tmp_path, "http://vps"), [], "<speak/>", "b", 600)
    assert path == tmp_path / "b.mp3"


@patch("src.orchestrator.PollyTTS")
@patch("src.orchestrator.VoxtralTTS")
def test_briefing_uses_polly_without_a_voxtral_server(voxtral_cls, polly_cls, tmp_path):
    synthesize_briefing(_audio_settings(tmp_path, ""), [], "<speak/>", "b", 600)
    voxtral_cls.assert_not_called()
    polly_cls.return_value.synthesize.assert_called_once()


@patch("src.orchestrator.split_at_pauses", return_value=["chunk"])
@patch("src.orchestrator.convert_for_alexa", return_value=["polly-chunk"])
def test_voxtral_audio_is_cut_at_pauses_and_polly_audio_keeps_its_converter(mock_convert, mock_split):
    from src.orchestrator import VOXTRAL_LOUDNESS, to_alexa_chunks

    assert to_alexa_chunks(Path("b.wav")) == ["chunk"]
    mock_split.assert_called_once_with(Path("b.wav"), filters=VOXTRAL_LOUDNESS)
    assert to_alexa_chunks(Path("b.mp3")) == ["polly-chunk"]


def test_http_client_logs_never_go_below_error(make_settings, tmp_path, monkeypatch):
    monkeypatch.setattr(logging.getLogger(), "handlers", [])
    monkeypatch.setattr(logging.getLogger(), "level", logging.WARNING)

    _setup_logging(make_settings(logging=LoggingConfig(level="DEBUG", log_dir=str(tmp_path / "logs"))))

    for name in ("urllib3.connectionpool", "urllib3.connection"):
        assert logging.getLogger(name).getEffectiveLevel() == logging.ERROR


def test_only_the_articles_the_briefing_cites_are_remembered():
    segments = [BriefingSegment("intro", "i"), BriefingSegment("news", "a", article=2),
                BriefingSegment("news", "b", article=9), BriefingSegment("news", "c")]

    assert _told(["first", "second"], segments) == ["second"]


def test_a_second_preparation_is_ignored_while_one_runs(make_settings, tmp_path):
    with patch("src.orchestrator.load_config", return_value=make_settings()), \
            patch("src.orchestrator._prepare") as prepare:
        prepare.side_effect = lambda *_: run_pipeline(tmp_path / "settings.yaml") if prepare.call_count == 1 else None
        run_pipeline(tmp_path / "settings.yaml")

    prepare.assert_called_once()
