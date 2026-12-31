import json
import logging
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from src.audio.gemini import GeminiUnavailable
from src.audio.voxtral import VoxtralUnavailable
from src.commands.common import PARIS, setup_logging
from src.commands.prepare import (
    BRIEFING_ENCODE_ARGS,
    _build_sources,
    _told,
    collect_all,
    run_pipeline,
    synthesize_briefing,
    to_alexa_chunks,
    voxtral_filters,
)
from src.config import LoggingConfig, Secrets, SourceConfig
from src.editor.briefing import BriefingSegment


@patch("src.commands.prepare.mp3_duration", return_value=120.0)
@patch("src.commands.prepare.cleanup_s3")
@patch("src.commands.prepare.upload_to_s3")
@patch("src.commands.prepare.split_at_pauses")
@patch("src.commands.prepare.PollyTTS")
@patch("src.commands.prepare.ha_publisher")
@patch("src.commands.prepare.generate_briefing")
@patch("src.commands.prepare.build_ssml")
@patch("src.commands.prepare.fetch_weather")
@patch("src.commands.prepare.collect_all")
@patch("src.commands.prepare.load_config")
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
    entity, _, attributes = mock_publisher.set_state.call_args.args
    assert entity == "sensor.veille_techno_briefing"
    assert (attributes["voix"], attributes["duree_secondes"]) == ("Polly", 240)
    assert attributes["sources_sans_article"] == ["Muette"]


@patch("src.commands.prepare.ha_publisher")
@patch("src.commands.prepare.collect_all")
@patch("src.commands.prepare.load_config")
def test_pipeline_aborts_when_not_enough_articles(
    mock_load_config, mock_collect, mock_publisher_cls, tmp_path, make_settings,
):
    mock_load_config.return_value = make_settings()
    mock_collect.return_value = [MagicMock() for _ in range(3)]
    mock_publisher = MagicMock()
    mock_publisher_cls.return_value = mock_publisher

    run_pipeline(config_path=tmp_path / "settings.yaml")

    mock_publisher.notify_failure.assert_called_once()


@patch("src.commands.prepare.ha_publisher")
@patch("src.commands.prepare.generate_briefing")
@patch("src.commands.prepare.fetch_weather")
@patch("src.commands.prepare.collect_all")
@patch("src.commands.prepare.load_config")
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


def _audio_settings(tmp_path, url, gemini_key=""):
    return MagicMock(secrets=Secrets(gemini_api_key=gemini_key), audio=MagicMock(voice="Lea", output_dir=str(tmp_path),
                                     voxtral_url=url, voxtral_voice="fr_female"))


@patch("src.commands.prepare.PollyTTS")
@patch("src.commands.prepare.VoxtralTTS")
def test_briefing_uses_voxtral_when_configured(voxtral_cls, polly_cls, tmp_path):
    voxtral_cls.return_value.synthesize.return_value = tmp_path / "b.wav"
    path, voice = synthesize_briefing(_audio_settings(tmp_path, "http://vps"), [], "<speak/>", "b", 600)
    assert path == tmp_path / "b.wav" and voice == "Voxtral"
    polly_cls.assert_not_called()


@patch("src.commands.prepare.PollyTTS")
@patch("src.commands.prepare.VoxtralTTS")
def test_briefing_falls_back_to_polly(voxtral_cls, polly_cls, tmp_path):
    voxtral_cls.return_value.synthesize.side_effect = VoxtralUnavailable("down")
    polly_cls.return_value.synthesize.return_value = tmp_path / "b.mp3"
    path, voice = synthesize_briefing(_audio_settings(tmp_path, "http://vps"), [], "<speak/>", "b", 600)
    assert path == tmp_path / "b.mp3" and voice == "Polly"


@patch("src.commands.prepare.PollyTTS")
@patch("src.commands.prepare.VoxtralTTS")
def test_briefing_uses_polly_without_a_voxtral_server(voxtral_cls, polly_cls, tmp_path):
    synthesize_briefing(_audio_settings(tmp_path, ""), [], "<speak/>", "b", 600)
    voxtral_cls.assert_not_called()
    polly_cls.return_value.synthesize.assert_called_once()


@pytest.mark.parametrize("failure", [None, GeminiUnavailable("HTTP 429"), AttributeError("SECRET")])
@patch("src.commands.prepare.PollyTTS")
@patch("src.commands.prepare.VoxtralTTS")
@patch("src.commands.prepare.GeminiTTS")
def test_a_gemini_key_takes_over_from_voxtral_with_polly_behind(
    gemini_cls, voxtral_cls, polly_cls, failure, tmp_path, caplog
):
    gemini_cls.return_value.synthesize.return_value = tmp_path / "b.wav"
    gemini_cls.return_value.synthesize.side_effect = failure
    settings = _audio_settings(tmp_path, "http://vps", gemini_key="k")

    _, voice = synthesize_briefing(settings, [], "<speak/>", "b", 600)

    assert voice == ("Polly" if failure else "Gemini")
    assert polly_cls.called is bool(failure)
    assert "SECRET" not in caplog.text
    voxtral_cls.assert_not_called()


@patch("src.commands.prepare.voxtral_filters", return_value="gain")
@patch("src.commands.prepare.split_at_pauses", return_value=["chunk"])
def test_only_voxtral_audio_has_its_loudness_raised(split, _filters):
    to_alexa_chunks(Path("b.wav"))
    split.assert_called_with(Path("b.wav"), filters="gain", encode=BRIEFING_ENCODE_ARGS)

    to_alexa_chunks(Path("b.mp3"))
    split.assert_called_with(Path("b.mp3"), filters="anull", fade=False, encode=BRIEFING_ENCODE_ARGS)


@pytest.mark.parametrize(("measured", "gain"), [("-27.1", "11.1"), ("-70.0", "20.0"), ("-12.0", "-4.0")])
def test_the_gain_brings_the_briefing_to_its_target(measured: str, gain: str):
    stderr = f"I: -99.0 LUFS\n  Integrated loudness:\n    I:         {measured} LUFS\n"
    run = MagicMock(return_value=MagicMock(returncode=0, stderr=stderr))

    assert voxtral_filters(Path("b.wav"), run) == f"highpass=f=60,volume={gain}dB,alimiter=limit=0.84:level=false"


def test_a_real_briefing_is_encoded_in_24_khz_mono(tmp_path: Path):
    raw = tmp_path / "b.wav"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=300:duration=2", "-ac", "1", "-ar", "24000",
         str(raw)], check=True,
    )

    (chunk,) = to_alexa_chunks(raw)

    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "stream=sample_rate,channels,bit_rate", "-of", "csv=p=0",
         str(chunk)], capture_output=True, text=True, check=True,
    )
    assert probe.stdout.strip() == "24000,1,48000"


def test_http_client_logs_never_go_below_error(make_settings, tmp_path, monkeypatch):
    monkeypatch.setattr(logging.getLogger(), "handlers", [])
    monkeypatch.setattr(logging.getLogger(), "level", logging.WARNING)

    setup_logging(make_settings(logging=LoggingConfig(level="DEBUG", log_dir=str(tmp_path / "logs"))))

    for name in ("urllib3.connectionpool", "urllib3.connection"):
        assert logging.getLogger(name).getEffectiveLevel() == logging.ERROR


def test_only_the_articles_the_briefing_cites_are_remembered():
    segments = [BriefingSegment("intro", "i"), BriefingSegment("news", "a", article=2),
                BriefingSegment("news", "b", article=9), BriefingSegment("news", "c")]

    assert _told(["first", "second"], segments) == ["second"]


def test_a_second_preparation_is_ignored_while_one_runs(make_settings, tmp_path):
    with patch("src.commands.prepare.load_config", return_value=make_settings()), \
            patch("src.commands.prepare._prepare") as prepare:
        prepare.side_effect = lambda *_: run_pipeline(tmp_path / "settings.yaml") if prepare.call_count == 1 else None
        run_pipeline(tmp_path / "settings.yaml")

    prepare.assert_called_once()


def test_without_any_claude_access_nothing_is_collected(make_settings, tmp_path):
    with patch("src.commands.prepare.load_config", return_value=make_settings(secrets=Secrets())), \
            patch("src.commands.prepare.ha_publisher") as publisher_cls, \
            patch("src.commands.prepare.collect_all") as collect:
        run_pipeline(tmp_path / "options.json")

    collect.assert_not_called()
    publisher_cls.return_value.notify_failure.assert_called_once()
