"""Veille Techno — Main pipeline orchestrator.

Usage: python -m src.orchestrator [--config path/to/settings.yaml]
"""
from __future__ import annotations

import argparse
import fcntl
import json
import logging
import time
from datetime import datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path
from zoneinfo import ZoneInfo

from src.audio.polly import PollyTTS, convert_for_alexa
from src.audio.voxtral import VoxtralTTS, VoxtralUnavailable, check_url, transcriber
from src.collector.base import Article, Source
from src.collector.dedup import deduplicate
from src.collector.github_trending import GitHubTrendingSource
from src.collector.hackernews import HackerNewsSource
from src.collector.history import drop_told, remember_told, silent_sources
from src.collector.rss import RSSSource
from src.config import Settings, load_config
from src.editor.briefing import BriefingSegment, generate_briefing
from src.editor.ssml import build_ssml
from src.files import write_json_atomic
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
TOLD_FILE = "told_articles.json"
SOURCES_FILE = "sources_state.json"
BRIEFING_MANIFEST = "latest_briefing.json"
PLAY_DONE_EVENT = "veille_techno_play_done"
NO_BRIEFING_MESSAGE = "Pas de briefing ce matin."
NO_BRIEFING_SPEECH_S = 5  # let the sentence end before the music starts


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
    # urllib3 logs whole request URLs, query string included, up to WARNING.
    logging.getLogger("urllib3").setLevel(logging.ERROR)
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


def collect_all(sources: list[Source], counts: dict[str, int] | None = None) -> list[Article]:
    """Fetch from all sources and deduplicate."""
    start = time.monotonic()
    all_articles: list[Article] = []
    for source in sources:
        if counts is not None:
            counts[source.name] = 0
        try:
            articles = source.fetch()
            all_articles.extend(articles)
            if counts is not None:
                counts[source.name] = len(articles)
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


def _told(articles: list[Article], segments: list[BriefingSegment]) -> list[Article]:
    """The articles the briefing is about."""
    numbers = {s.article for s in segments if s.article is not None}
    return [articles[n - 1] for n in sorted(numbers) if 0 < n <= len(articles)]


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
    """Execute the full briefing pipeline, unless a preparation is already running."""
    settings = load_config(config_path)
    _setup_logging(settings)
    # Two runs would write the same audio files.
    lock = Path(settings.audio.output_dir) / "prepare.lock"
    lock.parent.mkdir(parents=True, exist_ok=True)
    with open(lock, "w") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            logger.warning("A preparation is already running, ignoring this one")
            return
        _prepare(settings, budget_min)


def _prepare(settings: Settings, budget_min: float) -> None:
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
        counts: dict[str, int] = {}
        articles = collect_all(sources, counts)
        today_date = datetime.now(PARIS).date()
        media_dir = Path(settings.publisher.ha_media_dir)
        for name in silent_sources(counts, media_dir / SOURCES_FILE, today_date):
            logger.warning("Source %s has given nothing for a week", name)
            publisher.notify_failure(f"La source {name} ne donne plus rien depuis une semaine")
        articles = drop_told(articles, media_dir / TOLD_FILE, today_date)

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

        today = _today()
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

        # Manifest read by the play command, which only accepts today's briefing
        manifest = Path(settings.publisher.ha_media_dir) / BRIEFING_MANIFEST
        write_json_atomic(manifest, {"day": today, "duration": int(total_duration), "urls": s3_urls})
        logger.info("Briefing manifest saved to %s (duration: %ds)", manifest, int(total_duration))

        told = _told(articles, segments)
        if not told:
            logger.warning("The briefing cites no article: tomorrow may repeat these stories")
        remember_told(told, media_dir / TOLD_FILE, today_date)
        logger.info("=== Prepare complete ===")

    except Exception as e:
        logger.error("Pipeline failed: %s", e, exc_info=True)
        publisher.notify_failure(f"Pipeline failed: {e}")


def _today() -> str:
    return datetime.now(PARIS).date().isoformat()


def _read_briefing(manifest: Path, day: str) -> tuple[list[str], int] | None:
    """URLs and duration of the briefing prepared on `day`, or None."""
    try:
        data = json.loads(manifest.read_text(encoding="utf-8"))
        if data["day"] != day:
            logger.error("The last briefing is from %s, not %s", data["day"], day)
            return None
        urls, duration = [str(u) for u in data["urls"]], int(data["duration"])
    except (OSError, ValueError, KeyError, TypeError) as error:
        logger.error("No usable briefing at %s: %s", manifest, error)
        return None
    return (urls, duration) if urls else None


def play_briefing(config_path: Path, entities: tuple[str, ...] = ()) -> None:
    """Play today's briefing via notify.alexa_media audio tags.

    PLAY_DONE_EVENT is always fired, at once when nothing could be played, so that
    the Home Assistant automations chained to it still run.
    """
    settings = load_config(config_path)
    _setup_logging(settings)

    if not entities:
        logger.error("No entities specified — use --entities or play:entity1,entity2")
        return

    publisher = HomeAssistantPublisher(
        ha_media_dir=settings.publisher.ha_media_dir,
        ha_url=settings.secrets.ha_url,
        ha_token=settings.secrets.ha_token,
        media_player_entities=entities,
        s3_bucket=settings.publisher.s3_bucket,
    )
    played, ok = 0, False
    try:
        briefing = _read_briefing(Path(settings.publisher.ha_media_dir) / BRIEFING_MANIFEST, _today())
        if briefing is None:
            publisher.notify_failure("Aucun briefing du jour à lire")
            if publisher.play_tts(NO_BRIEFING_MESSAGE):
                time.sleep(NO_BRIEFING_SPEECH_S)
            return
        urls, duration = briefing
        for url in urls:
            if not publisher.play_tts(f"<audio src='{url}'/>"):
                publisher.notify_failure("La lecture du briefing a échoué")
                return
            played += 1
            logger.info("Chunk %d/%d triggered", played, len(urls))
        logger.info("Waiting %ds for playback to finish...", duration)
        time.sleep(duration)
        ok = True
    finally:
        publisher.fire_event(PLAY_DONE_EVENT, {"chunks": played, "ok": ok})
        logger.info("Play over (ok: %s), event fired", ok)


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
    workdir = Path(settings.audio.output_dir) / "radio"
    manifests_dir = Path(settings.publisher.ha_media_dir) / "radio"
    publisher = HomeAssistantPublisher(
        ha_media_dir=settings.publisher.ha_media_dir,
        ha_url=settings.secrets.ha_url,
        ha_token=settings.secrets.ha_token,
        s3_bucket=settings.publisher.s3_bucket,
    )
    if source != JOURNAL_SOURCE:
        try:
            record_podcast(
                source, now, workdir=workdir, manifests_dir=manifests_dir, bucket=settings.publisher.s3_bucket
            )
        except Exception:
            logger.error("Fetching the %s bulletin failed", source, exc_info=True)
            publisher.notify_failure(f"La récupération du flash {source} a échoué")
        return
    slot = slot_for(now)
    if slot is None:
        logger.warning("No franceinfo journal starts around %s, nothing to record", now.strftime("%H:%M:%S"))
        publisher.notify_failure(f"Journal non enregistré : commande reçue à {now:%H:%M}, hors créneau")
        return
    try:
        record_journal(
            slot,
            now.date().isoformat(),
            workdir=workdir,
            manifests_dir=manifests_dir,
            bucket=settings.publisher.s3_bucket,
        )
    except Exception:
        logger.error("Recording of journal %s failed", slot.name, exc_info=True)
        publisher.notify_failure(f"L'enregistrement du journal de {slot.name[:2]}h{slot.name[2:]} a échoué")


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
