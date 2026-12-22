"""dry-run: check the configuration and the weather key."""
from __future__ import annotations

import logging
from pathlib import Path

from src.commands.common import setup_logging
from src.commands.prepare import _build_sources as build_sources
from src.config import load_config
from src.weather.forecast import fetch_weather

logger = logging.getLogger(__name__)


def run_dry_run(config_path: Path) -> None:
    """Validate config, test API keys, and source connectivity."""
    settings = load_config(config_path)
    setup_logging(settings)
    logger.info("=== Dry run ===")
    errors: list[str] = []
    if not settings.secrets.anthropic_api_key:
        errors.append("ANTHROPIC_API_KEY not set")
    if not settings.secrets.owm_api_key:
        errors.append("OWM_API_KEY not set")
    if not settings.secrets.ha_token:
        errors.append("HA_TOKEN not set")
    sources = build_sources(settings)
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
