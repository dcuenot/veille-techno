import json
from pathlib import Path

import pytest
import yaml

from src.config import load_config

ROOT = Path(__file__).resolve().parent.parent
DEFAULTS = yaml.safe_load((ROOT / "config.yaml").read_text())["options"]


def write_options(tmp_path: Path, **changes) -> Path:
    path = tmp_path / "options.json"
    path.write_text(json.dumps({**DEFAULTS, **changes}))
    return path


def test_the_add_on_defaults_load_with_the_shared_source_list(tmp_path, monkeypatch):
    monkeypatch.setenv("APP_DIR", "/app")
    monkeypatch.setenv("MEDIA_DIR", "/media/veille-techno")
    monkeypatch.setenv("OWM_API_KEY", "owm")

    settings = load_config(write_options(tmp_path))

    assert settings.weather.city == "Paris"
    assert settings.audio.output_dir == "/app/output"
    assert settings.logging.log_dir == "/app/logs"
    assert settings.publisher.ha_media_dir == "/media/veille-techno"
    assert settings.secrets.owm_api_key == "owm"
    assert len(settings.sources) == 21
    assert all(s.url.startswith("https://") for s in settings.sources if s.type == "rss")


def test_quotes_in_an_option_are_just_text(tmp_path):
    settings = load_config(write_options(tmp_path, weather_city='L\'Haÿ "les" Roses: #1'))

    assert settings.weather.city == 'L\'Haÿ "les" Roses: #1'


def test_the_optional_options_may_be_missing(tmp_path):
    options = {k: v for k, v in DEFAULTS.items() if k not in ("voxtral_url", "fallback_model")}
    path = tmp_path / "options.json"
    path.write_text(json.dumps(options))

    settings = load_config(path)

    assert settings.audio.voxtral_url == ""
    assert settings.editor.fallback_model == "claude-sonnet-5-5"


def test_a_missing_file_is_an_error(tmp_path):
    with pytest.raises(FileNotFoundError):
        load_config(tmp_path / "nope.json")


def test_the_example_options_match_the_add_on_defaults():
    assert json.loads((ROOT / "config" / "options.example.json").read_text()) == DEFAULTS
