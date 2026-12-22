"""Veille Techno — Main pipeline orchestrator.

Usage: python -m src.orchestrator [--config path/to/settings.yaml]
"""
from __future__ import annotations

import argparse
import logging
import time
from datetime import date, datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path
from zoneinfo import ZoneInfo

from src.audio.polly import PollyTTS, convert_for_alexa
from src.audio.voxtral import VoxtralTTS, VoxtralUnavailable, check_url, transcriber
from src.collector.base import Article, Source
from src.collector.dedup import deduplicate
from src.collector.github_trending import GitHubTrendingSource
from src.collector.hackernews import HackerNewsSource
from src.collector.rss import RSSSource
from src.config import Settings, load_config
from src.editor.briefing import generate_briefing
from src.editor.ssml import build_ssml
from src.publisher.homeassistant import HomeAssistantPublisher
from src.publisher.s3 import cleanup_s3, upload_to_s3
from src.radio.journal import JOURNAL_SOURCE, play_journal, record_journal
from src.radio.podcast import record_podcast
from src.radio.slots import slot_for
from src.radio.split import split_at_pauses
from src.weather.forecast import fetch_weather

logger = logging.getLogger("veille_techno")

MIN_ARTICLES = 5
PARIS = ZoneInfo("Europe/Paris")
DEFAULT_BUDGET_MIN = 75


def _get_mp3_duration(mp3_path: Path) -> float:
    """Get duration of an MP3 file in seconds using ffprobe."""
    import subprocess
    result = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "default=noprint_wrappers=1:nokey=1", str(mp3_path)],
        capture_output=True, text=True, timeout=30,
    )
    return float(result.stdout.strip())


def _setup_logging(settings: Settings) -> None:
    """Configure rotating file + console logging."""
    root_logger = logging.getLogger()
    if root_logger.handlers:
        return
    log_dir = Path(settings.logging.log_dir)
    log_dir.mkdir(parents=True, exist_ok=True)
    file_handler = RotatingFileHandler(
        log_dir / "veille-techno.log", maxBytes=5_000_000, backupCount=7,
    )
    console_handler = logging.StreamHandler()
    formatter = logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    file_handler.setFormatter(formatter)
    console_handler.setFormatter(formatter)
    level_str = settings.logging.level.upper()
    level = logging.getLevelName(level_str)
    if not isinstance(level, int):
        raise ValueError(f"Invalid log level in config: {settings.logging.level!r}")
    root_logger.setLevel(level)
    root_logger.addHandler(file_handler)
    root_logger.addHandler(console_handler)


def _build_sources(settings: Settings) -> list[Source]:
    """Build source instances from config."""
    sources: list[Source] = []
    for src_cfg in settings.sources:
        if src_cfg.type == "rss":
            sources.append(RSSSource(name=src_cfg.name, category=src_cfg.category, url=src_cfg.url))
        elif src_cfg.type == "hackernews":
            sources.append(HackerNewsSource(name=src_cfg.name, category=src_cfg.category))
        elif src_cfg.type == "github_trending":
            sources.append(GitHubTrendingSource(name=src_cfg.name, category=src_cfg.category))
    return sources


def collect_all(sources: list[Source]) -> list[Article]:
    """Fetch from all sources and deduplicate."""
    start = time.monotonic()
    all_articles: list[Article] = []
    for source in sources:
        try:
            articles = source.fetch()
            all_articles.extend(articles)
            logger.info("  %s: %d articles", source.name, len(articles))
        except Exception:
            logger.warning("  %s: FAILED", source.name, exc_info=True)
    deduped = deduplicate(all_articles)
    elapsed = time.monotonic() - start
    logger.info(
        "Collection complete: %d raw -> %d deduped in %.1fs",
        len(all_articles), len(deduped), elapsed,
    )
    return deduped


# Voxtral (WAV) comes out much quieter than Polly.
VOXTRAL_LOUDNESS = "loudnorm=I=-16:TP=-1.5"


def to_alexa_chunks(audio: Path) -> list[Path]:
    """Alexa-sized MP3 chunks; Voxtral audio is cut at the pauses between sentences."""
    if audio.suffix == ".wav":
        return split_at_pauses(audio, filters=VOXTRAL_LOUDNESS)
    return convert_for_alexa(audio)


def synthesize_briefing(settings: Settings, segments: list, ssml: str, name: str, budget_s: float) -> Path:
    """Voxtral on the VPS when configured, Polly otherwise or as a fallback."""
    if settings.audio.voxtral_url:
        engine = VoxtralTTS(
            settings.audio.voxtral_url, settings.audio.voxtral_voice, settings.audio.output_dir,
            transcribe=transcriber(check_url(settings.audio.voxtral_url)),
        )
        try:
            return engine.synthesize(segments, name, budget_s)
        except VoxtralUnavailable as error:
            logger.warning("Voxtral unavailable, falling back to Polly: %s", error)
    return PollyTTS(voice=settings.audio.voice, output_dir=settings.audio.output_dir).synthesize(ssml, name)


def run_pipeline(config_path: Path, budget_min: float = DEFAULT_BUDGET_MIN) -> None:
    """Execute the full briefing pipeline."""
    settings = load_config(config_path)
    _setup_logging(settings)
    logger.info("=== Veille Techno pipeline started ===")

    publisher = HomeAssistantPublisher(
        ha_media_dir=settings.publisher.ha_media_dir,
        ha_url=settings.secrets.ha_url,
        ha_token=settings.secrets.ha_token,
        s3_bucket=settings.publisher.s3_bucket,
    )

    try:
        logger.info("Step 1: Collecting articles...")
        sources = _build_sources(settings)
        articles = collect_all(sources)

        if len(articles) < MIN_ARTICLES:
            msg = f"Not enough articles ({len(articles)}/{MIN_ARTICLES})"
            logger.warning(msg)
            publisher.notify_failure(msg)
            return

        logger.info("Step 2: Fetching weather...")
        start = time.monotonic()
        weather = fetch_weather(
            lat=settings.weather.lat,
            lon=settings.weather.lon,
            api_key=settings.secrets.owm_api_key,
        )
        if weather:
            logger.info(
                "Weather: %s, %.0f°C in %.1fs",
                weather.description, weather.temp_current, time.monotonic() - start,
            )
        else:
            logger.warning("Weather unavailable in %.1fs — will be omitted", time.monotonic() - start)

        logger.info("Step 3: Generating briefing...")
        start = time.monotonic()
        segments = generate_briefing(
            articles=articles,
            weather=weather,
            api_key=settings.secrets.anthropic_api_key,
            oauth_token=settings.secrets.claude_oauth_token,
            model=settings.editor.model,
            fallback_model=settings.editor.fallback_model,
            max_general_news=settings.editor.max_general_news,
            max_tech_news=settings.editor.max_tech_news,
        )
        logger.info("Briefing: %d segments in %.1fs", len(segments), time.monotonic() - start)

        logger.info("Step 4: Synthesizing audio...")
        start = time.monotonic()
        ssml = build_ssml(segments)

        # Save SSML for debugging
        ssml_path = Path(settings.publisher.ha_media_dir) / "latest_briefing.ssml"
        ssml_path.parent.mkdir(parents=True, exist_ok=True)
        ssml_path.write_text(ssml, encoding="utf-8")
        logger.info("SSML saved to %s (%d chars)", ssml_path, len(ssml))

        today = date.today().isoformat()
        mp3_path = synthesize_briefing(settings, segments, ssml, f"briefing-{today}", budget_min * 60)
        logger.info("Audio synthesized in %.1fs", time.monotonic() - start)

        logger.info("Step 5: Converting for Alexa...")
        start = time.monotonic()
        alexa_chunks = to_alexa_chunks(mp3_path)
        if mp3_path.suffix == ".wav":
            mp3_path.unlink(missing_ok=True)
        total_duration = sum(_get_mp3_duration(p) for p in alexa_chunks)
        logger.info(
            "Converted in %.1fs (%d chunk(s), %.0fs total)",
            time.monotonic() - start, len(alexa_chunks), total_duration,
        )

        logger.info("Step 6: Uploading to S3...")
        start = time.monotonic()
        if not settings.publisher.s3_bucket:
            logger.error("No S3 bucket configured — cannot upload")
            publisher.notify_failure("No S3 bucket configured")
            return
        s3_urls = []
        for chunk_path in alexa_chunks:
            url = upload_to_s3(chunk_path, settings.publisher.s3_bucket)
            s3_urls.append(url)
        cleanup_s3(settings.publisher.s3_bucket)
        logger.info("Uploaded %d chunk(s) in %.1fs", len(s3_urls), time.monotonic() - start)

        # Save S3 URLs and duration for play command
        url_path = Path(settings.publisher.ha_media_dir) / "latest_briefing_url.txt"
        url_path.parent.mkdir(parents=True, exist_ok=True)
        url_path.write_text("\n".join(s3_urls), encoding="utf-8")
        duration_path = Path(settings.publisher.ha_media_dir) / "latest_briefing_duration.txt"
        duration_path.write_text(str(int(total_duration)), encoding="utf-8")
        logger.info("S3 URLs saved to %s (duration: %ds)", url_path, int(total_duration))

        logger.info("=== Prepare complete ===")

    except Exception as e:
        logger.error("Pipeline failed: %s", e, exc_info=True)
        publisher.notify_failure(f"Pipeline failed: {e}")


def play_briefing(config_path: Path, entities: tuple[str, ...] = ()) -> None:
    """Read saved S3 URLs and play MP3 chunks via notify.alexa_media audio tags."""
    settings = load_config(config_path)
    _setup_logging(settings)

    if not entities:
        logger.error("No entities specified — use --entities or play:entity1,entity2")
        return

    url_path = Path(settings.publisher.ha_media_dir) / "latest_briefing_url.txt"
    if not url_path.exists():
        logger.error("No briefing URL found at %s — run --prepare first", url_path)
        return

    content = url_path.read_text(encoding="utf-8").strip()
    if not content:
        logger.error("Briefing URL file is empty at %s", url_path)
        return

    s3_urls = [u for u in content.splitlines() if u.strip()]

    publisher = HomeAssistantPublisher(
        ha_media_dir=settings.publisher.ha_media_dir,
        ha_url=settings.secrets.ha_url,
        ha_token=settings.secrets.ha_token,
        media_player_entities=entities,
        s3_bucket=settings.publisher.s3_bucket,
    )
    # Read saved duration
    duration_path = Path(settings.publisher.ha_media_dir) / "latest_briefing_duration.txt"
    briefing_duration = 0
    if duration_path.exists():
        try:
            briefing_duration = int(duration_path.read_text(encoding="utf-8").strip())
        except (ValueError, OSError):
            logger.warning("Could not read briefing duration, will not wait")

    for i, url in enumerate(s3_urls):
        message = f"<audio src='{url}'/>"
        publisher.play_tts(message)
        logger.info("Chunk %d/%d triggered", i + 1, len(s3_urls))

    if briefing_duration > 0:
        logger.info("Waiting %ds for playback to finish...", briefing_duration)
        time.sleep(briefing_duration)
    else:
        logger.warning("No duration info — firing event immediately")

    publisher.fire_event("veille_techno_play_done", {"chunks": len(s3_urls)})
    logger.info("Play complete, event fired")


def run_dry_run(config_path: Path) -> None:
    """Validate config, test API keys, and source connectivity."""
    settings = load_config(config_path)
    _setup_logging(settings)
    logger.info("=== Dry run ===")
    errors: list[str] = []
    if not settings.secrets.anthropic_api_key:
        errors.append("ANTHROPIC_API_KEY not set")
    if not settings.secrets.owm_api_key:
        errors.append("OWM_API_KEY not set")
    if not settings.secrets.ha_token:
        errors.append("HA_TOKEN not set")
    sources = _build_sources(settings)
    logger.info("Configured %d sources", len(sources))
    weather = fetch_weather(
        lat=settings.weather.lat,
        lon=settings.weather.lon,
        api_key=settings.secrets.owm_api_key,
    )
    if weather:
        logger.info("Weather OK: %s", weather.description)
    else:
        errors.append("Weather API failed")
    if errors:
        for e in errors:
            logger.error("  %s", e)
        logger.error("Dry run FAILED")
    else:
        logger.info("Dry run OK — all checks passed")


def radio_record(config_path: Path, source: str = JOURNAL_SOURCE) -> None:
    """Prepare one bulletin.

    franceinfo: record the journal starting now (called at HH:59:50 / HH:29:50).
    eco, sport: fetch the latest published episode.
    """
    settings = load_config(config_path)
    _setup_logging(settings)
    now = datetime.now(PARIS)
    if source != JOURNAL_SOURCE:
        try:
            record_podcast(
                source,
                now,
                workdir=Path(settings.audio.output_dir) / "radio",
                manifests_dir=Path(settings.publisher.ha_media_dir) / "radio",
                bucket=settings.publisher.s3_bucket,
            )
        except Exception:
            logger.error("Fetching the %s bulletin failed", source, exc_info=True)
        return
    slot = slot_for(now)
    if slot is None:
        logger.warning("No franceinfo journal starts around %s, nothing to record", now.strftime("%H:%M:%S"))
        return
    try:
        record_journal(
            slot,
            now.date().isoformat(),
            workdir=Path(settings.audio.output_dir) / "radio",
            manifests_dir=Path(settings.publisher.ha_media_dir) / "radio",
            bucket=settings.publisher.s3_bucket,
        )
    except Exception:
        logger.error("Recording of journal %s failed", slot.name, exc_info=True)


def radio_play(
    config_path: Path, entities: tuple[str, ...], sources: tuple[str, ...] = (JOURNAL_SOURCE,)
) -> None:
    """Play today's bulletins on the given Echo entities."""
    settings = load_config(config_path)
    _setup_logging(settings)
    publisher = HomeAssistantPublisher(
        ha_media_dir=settings.publisher.ha_media_dir,
        ha_url=settings.secrets.ha_url,
        ha_token=settings.secrets.ha_token,
        media_player_entities=entities,
        s3_bucket=settings.publisher.s3_bucket,
    )
    play_journal(
        Path(settings.publisher.ha_media_dir) / "radio",
        datetime.now(PARIS).date().isoformat(),
        publisher,
        sources=sources,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Veille Techno Briefing")
    parser.add_argument(
        "--config",
        type=Path,
        default=Path("config/settings.yaml"),
        help="Path to settings.yaml",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate config and test API connectivity",
    )
    parser.add_argument(
        "--prepare",
        action="store_true",
        help="Collect news, generate briefing, save text (no TTS)",
    )
    parser.add_argument(
        "--play",
        action="store_true",
        help="Play the latest saved briefing via TTS",
    )
    parser.add_argument(
        "--budget-minutes",
        type=float,
        default=DEFAULT_BUDGET_MIN,
        help="Time allowed to Voxtral before falling back to Polly",
    )
    parser.add_argument(
        "--entities",
        type=str,
        default=None,
        help="Comma-separated media_player entity IDs (overrides config)",
    )
    parser.add_argument(
        "--radio-record",
        action="store_true",
        help="Record the franceinfo journal starting now",
    )
    parser.add_argument(
        "--radio-play",
        action="store_true",
        help="Play today's latest recorded journal (needs --entities)",
    )
    parser.add_argument(
        "--sources",
        type=str,
        default=JOURNAL_SOURCE,
        help="Radio bulletins, comma-separated and in order: franceinfo, eco, sport",
    )
    args = parser.parse_args()
    sources = tuple(s.strip() for s in args.sources.split(",") if s.strip())
    if args.radio_record:
        for source in sources:
            radio_record(args.config, source)
    elif args.radio_play:
        entities = tuple(e.strip() for e in (args.entities or "").split(",") if e.strip())
        radio_play(args.config, entities=entities, sources=sources)
    elif args.dry_run:
        run_dry_run(args.config)
    elif args.play:
        entities = tuple(e.strip() for e in args.entities.split(",")) if args.entities else ()
        play_briefing(args.config, entities=entities)
    elif args.prepare:
        run_pipeline(args.config, budget_min=args.budget_minutes)
    else:
        run_pipeline(args.config)


if __name__ == "__main__":
    main()
