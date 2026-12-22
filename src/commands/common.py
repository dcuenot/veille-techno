"""What every command shares."""
from __future__ import annotations

import logging
from datetime import datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path
from zoneinfo import ZoneInfo

from src.config import Settings
from src.publisher.homeassistant import HomeAssistantPublisher

PARIS = ZoneInfo("Europe/Paris")


def today() -> str:
    return datetime.now(PARIS).date().isoformat()


def setup_logging(settings: Settings) -> None:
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


def ha_publisher(settings: Settings, entities: tuple[str, ...] = ()) -> HomeAssistantPublisher:
    return HomeAssistantPublisher(settings.secrets.ha_url, settings.secrets.ha_token, entities)
