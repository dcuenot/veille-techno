from pathlib import Path

import pytest

from src.config import (
    AudioConfig,
    EditorConfig,
    LoggingConfig,
    PublisherConfig,
    Secrets,
    Settings,
    WeatherConfig,
)


@pytest.fixture
def make_settings(tmp_path: Path):
    """Build Settings rooted in tmp_path; keyword arguments replace whole sections."""

    def build(**overrides) -> Settings:
        values = dict(
            timezone="Europe/Paris",
            weather=WeatherConfig(city="Test", lat=0.0, lon=0.0),
            editor=EditorConfig(model="claude-haiku-4-5-20251001", max_general_news=5, max_tech_news=10),
            audio=AudioConfig(engine="polly", voice="Lea", output_dir=str(tmp_path), retention_days=7),
            publisher=PublisherConfig(ha_media_dir=str(tmp_path / "ha"), s3_bucket="test-bucket"),
            logging=LoggingConfig(level="INFO", log_dir=str(tmp_path / "logs")),
            sources=(),
            secrets=Secrets(anthropic_api_key="test", owm_api_key="test",
                            ha_url="http://localhost:8123", ha_token="test"),
        )
        values.update(overrides)
        return Settings(**values)

    return build
