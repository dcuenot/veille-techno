"""check: try every service the add-on depends on and report in Home Assistant."""
from __future__ import annotations

import logging
import tempfile
from pathlib import Path
from typing import Callable

import anthropic
import boto3
import requests
from botocore.exceptions import BotoCoreError

from src.audio.gemini import request_speech
from src.audio.voxtral import check_url, fetch_speech, transcriber
from src.commands.common import ha_publisher, setup_logging
from src.commands.prepare import MIN_ARTICLES, NO_CLAUDE_MESSAGE, _build_sources, collect_all
from src.config import Settings, load_config
from src.editor.claude_cli import ask_claude_cli
from src.publisher.s3 import PUBLIC_PREFIX, upload_to_s3
from src.weather.forecast import fetch_weather

logger = logging.getLogger(__name__)

TITLE = "Veille Techno - Vérification"
PHRASE = "Ceci est une vérification de la synthèse vocale."


def _weather(settings: Settings) -> str:
    weather = fetch_weather(settings.weather.lat, settings.weather.lon, settings.secrets.owm_api_key)
    if weather is None:
        raise RuntimeError("pas de réponse, voir le journal")
    return weather.city


def _sources(settings: Settings) -> str:
    counts: dict[str, int] = {}
    articles = collect_all(_build_sources(settings), counts)
    empty = sorted(name for name, count in counts.items() if not count)
    if len(articles) < MIN_ARTICLES:
        raise RuntimeError(f"seulement {len(articles)} article(s)")
    return f"{len(articles)} articles" + (f", rien de : {', '.join(empty)}" if empty else "")


def _subscription(settings: Settings) -> str:
    ask_claude_cli("Réponds OK.", "OK ?", settings.editor.model, settings.secrets.claude_oauth_token)
    return settings.editor.model


def _api(settings: Settings) -> str:
    client = anthropic.Anthropic(api_key=settings.secrets.anthropic_api_key)
    models = {settings.editor.model, settings.editor.fallback_model or settings.editor.model}
    for model in models:
        client.models.retrieve(model)
    return ", ".join(sorted(models))


def _polly(settings: Settings) -> str:
    boto3.client("polly").synthesize_speech(
        Text="ok", OutputFormat="mp3", VoiceId=settings.audio.voice, Engine="neural"
    )
    return settings.audio.voice


def _gemini(settings: Settings) -> str:
    audio = settings.audio
    parts = request_speech(settings.secrets.gemini_api_key, audio.gemini_model, audio.gemini_voice, PHRASE, 120)
    if not parts:
        raise RuntimeError("réponse sans son")
    return f"{audio.gemini_model}, voix {audio.gemini_voice}"


def _s3(settings: Settings) -> str:
    """Upload a file, read it back without credentials as Alexa does, delete it."""
    bucket = settings.publisher.s3_bucket
    if not bucket:
        raise RuntimeError("aucun bucket configuré")
    with tempfile.TemporaryDirectory() as folder:
        probe = Path(folder) / "check.mp3"
        probe.write_bytes(b"check")
        url = upload_to_s3(probe, bucket)
    try:
        response = requests.get(url, timeout=15)
        if response.status_code != 200:
            raise RuntimeError(f"lecture publique refusée (HTTP {response.status_code})")
        boto3.client("s3").list_objects_v2(Bucket=bucket, Prefix=PUBLIC_PREFIX, MaxKeys=1)  # cleanup needs it
    finally:
        key = url[url.index(PUBLIC_PREFIX):]
        boto3.client("s3").delete_object(Bucket=bucket, Key=key)
    return bucket


def _voxtral(settings: Settings) -> str:
    wav = fetch_speech(settings.audio.voxtral_url, settings.audio.voxtral_voice, PHRASE, 120)
    transcriber(check_url(settings.audio.voxtral_url))(wav)
    return "synthèse et relecture"


def checks(settings: Settings) -> list[tuple[str, Callable[[], str]]]:
    secrets = settings.secrets
    found: list[tuple[str, Callable[[Settings], str]]] = [("Météo", _weather), ("Sources", _sources)]
    if secrets.claude_oauth_token:
        found.append(("Claude (abonnement)", _subscription))
    if secrets.anthropic_api_key:
        found.append(("Claude (API)", _api))
    found += [("Polly", _polly), ("S3", _s3)]
    if secrets.gemini_api_key:
        found.append(("Gemini (voix)", _gemini))
    if settings.audio.voxtral_url:
        found.append(("Voxtral et Whisper", _voxtral))
    return [(name, lambda run=run: run(settings)) for name, run in found]


def run_check(config_path: Path) -> None:
    settings = load_config(config_path)
    setup_logging(settings)
    publisher = ha_publisher(settings)

    lines = []
    todo = [("Home Assistant", lambda: publisher.reachable() or "API"), *checks(settings)]
    if not (settings.secrets.claude_oauth_token or settings.secrets.anthropic_api_key):
        lines.append(f"❌ Claude : {NO_CLAUDE_MESSAGE}")
    for name, run in todo:
        try:
            lines.append(f"✅ {name} : {run()}")
        except Exception as error:
            # The text of a request or AWS error may quote a URL or a header with a key in it.
            hidden = (requests.RequestException, BotoCoreError)
            reason = type(error).__name__ if isinstance(error, hidden) else error
            lines.append(f"❌ {name} : {reason}")
    for line in lines:
        logger.info(line)
    publisher.notify(TITLE, "\n\n".join(lines))
