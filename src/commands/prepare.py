"""prepare: collect the news, write the briefing, voice it and upload it."""
from __future__ import annotations

import fcntl
import logging
import re
import subprocess
import time
from datetime import datetime
from pathlib import Path
from typing import Callable

from src.audio.gemini import GeminiTTS, GeminiUnavailable
from src.audio.polly import PollyTTS
from src.audio.probe import mp3_duration
from src.audio.voxtral import VoxtralTTS, VoxtralUnavailable, check_url, transcriber
from src.collector.base import Article, Source
from src.collector.dedup import deduplicate
from src.collector.github_trending import GitHubTrendingSource
from src.collector.hackernews import HackerNewsSource
from src.collector.history import drop_told, remember_told, silent_sources
from src.collector.rss import RSSSource
from src.commands.common import PARIS, ha_publisher, setup_logging, today
from src.config import Settings, load_config
from src.editor.briefing import BriefingSegment, generate_briefing
from src.editor.ssml import build_ssml
from src.files import write_json_atomic
from src.publisher.s3 import cleanup_s3, upload_to_s3
from src.radio.split import split_at_pauses
from src.weather.forecast import fetch_weather

logger = logging.getLogger(__name__)

MIN_ARTICLES = 5
DEFAULT_BUDGET_MIN = 75
TOLD_FILE = "told_articles.json"
SOURCES_FILE = "sources_state.json"
BRIEFING_MANIFEST = "latest_briefing.json"
BRIEFING_SENSOR = "sensor.veille_techno_briefing"
NO_CLAUDE_MESSAGE = "Aucun accès Claude : renseigner le token d'abonnement ou la clé API"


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


# A voice alone: one channel keeps the whole bitrate, and 24 kHz (what Voxtral produces,
# and the most Alexa takes) keeps the consonants. The radio chunks keep their own settings.
BRIEFING_ENCODE_ARGS = ["-ac", "1", "-codec:a", "libmp3lame", "-b:a", "48k", "-ar", "24000"]
# The WAV voices (Voxtral, Gemini): one gain for the whole briefing, to a level close to Polly's.
VOXTRAL_TARGET_LUFS = -16.0
MAX_GAIN_DB = 20.0


def voxtral_filters(audio: Path, run: Callable = subprocess.run) -> str:
    """A constant gain to the target loudness, and a limiter holding the peaks."""
    result = run(
        ["ffmpeg", "-nostats", "-i", str(audio), "-af", "ebur128", "-f", "null", "-"],
        capture_output=True, text=True, timeout=120,
    )
    measured = re.findall(r"I:\s+(-?\d+(?:\.\d+)?) LUFS", result.stderr)
    if result.returncode != 0 or not measured:
        raise RuntimeError(f"ffmpeg could not measure the loudness of {audio.name}")
    gain = min(VOXTRAL_TARGET_LUFS - float(measured[-1]), MAX_GAIN_DB)
    return f"highpass=f=60,volume={gain:.1f}dB,alimiter=limit=0.84:level=false"


def to_alexa_chunks(audio: Path) -> list[Path]:
    """Alexa-sized MP3 chunks, cut at the pauses between sentences."""
    if audio.suffix == ".wav":
        return split_at_pauses(audio, filters=voxtral_filters(audio), encode=BRIEFING_ENCODE_ARGS)
    # Polly ends on its last word.
    return split_at_pauses(audio, filters="anull", fade=False, encode=BRIEFING_ENCODE_ARGS)


def _told(articles: list[Article], segments: list[BriefingSegment]) -> list[Article]:
    """The articles the briefing is about."""
    numbers = {s.article for s in segments if s.article is not None}
    return [articles[n - 1] for n in sorted(numbers) if 0 < n <= len(articles)]


def synthesize_briefing(
    settings: Settings, segments: list, ssml: str, name: str, budget_s: float
) -> tuple[Path, str]:
    """The audio and the engine that voiced it.

    Gemini when a key is set, else Voxtral when a server is set. Polly otherwise, or when they fail.
    """
    if settings.secrets.gemini_api_key:
        gemini = GeminiTTS(
            settings.secrets.gemini_api_key, settings.audio.gemini_voice, settings.audio.gemini_model,
            settings.audio.output_dir,
        )
        try:
            return gemini.synthesize(segments, name, budget_s), "Gemini"
        except GeminiUnavailable as error:
            logger.warning("Gemini unavailable, falling back to Polly: %s", error)
        except Exception as error:  # whatever happens, there must be a briefing
            # The type only: the text of an unforeseen error might quote the key.
            logger.warning("Gemini failed, falling back to Polly: %s", type(error).__name__)
    elif settings.audio.voxtral_url:
        engine = VoxtralTTS(
            settings.audio.voxtral_url, settings.audio.voxtral_voice, settings.audio.output_dir,
            transcribe=transcriber(check_url(settings.audio.voxtral_url)),
        )
        try:
            return engine.synthesize(segments, name, budget_s), "Voxtral"
        except VoxtralUnavailable as error:
            logger.warning("Voxtral unavailable, falling back to Polly: %s", error)
    polly = PollyTTS(voice=settings.audio.voice, output_dir=settings.audio.output_dir)
    return polly.synthesize(ssml, name), "Polly"


def run_pipeline(config_path: Path, budget_min: float = DEFAULT_BUDGET_MIN) -> None:
    """Execute the full briefing pipeline, unless a preparation is already running."""
    settings = load_config(config_path)
    setup_logging(settings)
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

    publisher = ha_publisher(settings)

    if not (settings.secrets.claude_oauth_token or settings.secrets.anthropic_api_key):
        logger.error(NO_CLAUDE_MESSAGE)
        publisher.notify_failure(NO_CLAUDE_MESSAGE)
        return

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

        day = today()
        mp3_path, voice = synthesize_briefing(settings, segments, ssml, f"briefing-{day}", budget_min * 60)
        logger.info("Audio synthesized in %.1fs", time.monotonic() - start)

        logger.info("Step 5: Converting for Alexa...")
        start = time.monotonic()
        alexa_chunks = to_alexa_chunks(mp3_path)
        mp3_path.unlink(missing_ok=True)
        durations = [mp3_duration(p) for p in alexa_chunks]
        total_duration = sum(durations)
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
        for chunk_path in alexa_chunks:
            chunk_path.unlink(missing_ok=True)
        logger.info("Uploaded %d chunk(s) in %.1fs", len(s3_urls), time.monotonic() - start)

        # Manifest read by the play command, which only accepts today's briefing
        manifest = Path(settings.publisher.ha_media_dir) / BRIEFING_MANIFEST
        write_json_atomic(manifest, {
            "day": day, "duration": int(total_duration), "urls": s3_urls, "durations": durations,
        })
        logger.info("Briefing manifest saved to %s (duration: %ds)", manifest, int(total_duration))

        told = _told(articles, segments)
        if not told:
            logger.warning("The briefing cites no article: tomorrow may repeat these stories")
        remember_told(told, media_dir / TOLD_FILE, today_date)
        publisher.set_state(BRIEFING_SENSOR, datetime.now(PARIS).isoformat(timespec="seconds"), {
            "friendly_name": "Dernier briefing",
            "device_class": "timestamp",
            "duree_secondes": int(total_duration),
            "voix": voice,
            "sources_sans_article": sorted(name for name, count in counts.items() if not count),
        })
        logger.info("=== Prepare complete ===")

    except Exception as e:
        logger.error("Pipeline failed: %s", e, exc_info=True)
        publisher.notify_failure(f"Pipeline failed: {e}")
