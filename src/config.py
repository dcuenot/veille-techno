from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path

import yaml
from dotenv import load_dotenv


@dataclass(frozen=True)
class WeatherConfig:
    city: str
    lat: float
    lon: float


@dataclass(frozen=True)
class EditorConfig:
    model: str
    max_general_news: int
    max_tech_news: int
    fallback_model: str = "claude-sonnet-5-6"


@dataclass(frozen=True)
class AudioConfig:
    voice: str
    output_dir: str
    voxtral_url: str = ""
    voxtral_voice: str = "fr_female"
    gemini_voice: str = "Kore"
    gemini_model: str = "gemini-3.8-flash-lite-tts"


@dataclass(frozen=True)
class PublisherConfig:
    ha_media_dir: str
    s3_bucket: str = ""


@dataclass(frozen=True)
class LoggingConfig:
    level: str
    log_dir: str


@dataclass(frozen=True)
class SourceConfig:
    name: str
    type: str
    category: str
    url: str = ""


@dataclass(frozen=True)
class Secrets:
    anthropic_api_key: str = ""
    claude_oauth_token: str = ""
    aws_access_key_id: str = ""
    aws_secret_access_key: str = ""
    aws_default_region: str = "eu-west-3"
    owm_api_key: str = ""
    gemini_api_key: str = ""
    ha_url: str = ""
    ha_token: str = ""


@dataclass(frozen=True)
class Settings:
    weather: WeatherConfig
    editor: EditorConfig
    audio: AudioConfig
    publisher: PublisherConfig
    logging: LoggingConfig
    sources: tuple[SourceConfig, ...]
    secrets: Secrets = field(default_factory=Secrets)


SOURCES_FILE = Path(__file__).resolve().parent.parent / "config" / "sources.yaml"


def load_config(options_path: Path) -> Settings:
    """Settings from the add-on options, the source list and environment variables.

    Secrets come from the environment only (run.sh exports them from the options).
    APP_DIR holds the audio and the logs, MEDIA_DIR what outlives the container.
    """
    options = json.loads(options_path.read_text(encoding="utf-8"))
    fallback = options.get("fallback_model")
    load_dotenv()
    app_dir = Path(os.environ.get("APP_DIR", "."))
    sources = yaml.safe_load(SOURCES_FILE.read_text(encoding="utf-8"))["sources"]

    secrets = Secrets(
        anthropic_api_key=os.environ.get("ANTHROPIC_API_KEY", ""),
        claude_oauth_token=os.environ.get("CLAUDE_CODE_OAUTH_TOKEN", ""),
        aws_access_key_id=os.environ.get("AWS_ACCESS_KEY_ID", ""),
        aws_secret_access_key=os.environ.get("AWS_SECRET_ACCESS_KEY", ""),
        aws_default_region=os.environ.get("AWS_DEFAULT_REGION", "eu-west-3"),
        owm_api_key=os.environ.get("OWM_API_KEY", ""),
        gemini_api_key=os.environ.get("GEMINI_API_KEY", "").strip(),  # pasted keys
        ha_url=os.environ.get("HA_URL", ""),
        ha_token=os.environ.get("HA_TOKEN", ""),
    )

    return Settings(
        weather=WeatherConfig(
            city=options["weather_city"], lat=float(options["weather_lat"]), lon=float(options["weather_lon"])
        ),
        editor=EditorConfig(
            model=options["editor_model"],
            # empty means "same as the editor model"
            fallback_model="claude-sonnet-5-6" if fallback is None else fallback,
            max_general_news=int(options["max_general_news"]),
            max_tech_news=int(options["max_tech_news"]),
        ),
        audio=AudioConfig(
            voice=options["polly_voice"],
            output_dir=str(app_dir / "output"),
            voxtral_url=options.get("voxtral_url") or "",
            gemini_voice=options.get("gemini_voice") or AudioConfig.gemini_voice,
            gemini_model=options.get("gemini_model") or AudioConfig.gemini_model,
        ),
        publisher=PublisherConfig(
            ha_media_dir=os.environ.get("MEDIA_DIR", "media"), s3_bucket=options.get("s3_bucket") or ""
        ),
        logging=LoggingConfig(level=options.get("log_level") or "INFO", log_dir=str(app_dir / "logs")),
        sources=tuple(SourceConfig(**source) for source in sources),
        secrets=secrets,
    )
