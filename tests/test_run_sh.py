"""Drive run.sh with a fake python3 that records how the orchestrator is called."""
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from src.config import load_config

RUN_SH = Path(__file__).resolve().parent.parent / "run.sh"

pytestmark = pytest.mark.skipif(not shutil.which("jq"), reason="jq is required by run.sh")

OPTIONS = {
    "anthropic_api_key": "k", "claude_oauth_token": "", "aws_access_key_id": "a",
    "aws_secret_access_key": "s", "aws_default_region": "eu-west-3", "owm_api_key": "o",
    "polly_voice": "Lea", "voxtral_url": "", "weather_city": "Testville", "weather_lat": 1.0,
    "weather_lon": 2.0, "s3_bucket": "bucket", "editor_model": "m", "fallback_model": "f",
    "max_general_news": 5, "max_tech_news": 15, "log_level": "INFO",
}


def run_addon(tmp_path: Path, commands: str, fake_exit: int = 0) -> subprocess.CompletedProcess:
    options = tmp_path / "options.json"
    options.write_text(json.dumps(OPTIONS))
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    fake = bin_dir / "python3"
    fake.write_text(f'#!/bin/sh\necho "$@" >> "{tmp_path}/calls"\nexit {fake_exit}\n')
    fake.chmod(0o755)
    env = {
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "OPTIONS_FILE": str(options),
        "APP_DIR": str(tmp_path / "app"),
        "MEDIA_DIR": str(tmp_path / "media"),
        "SUPERVISOR_TOKEN": "t",
    }
    return subprocess.run(
        ["bash", str(RUN_SH)], input=commands, env=env, capture_output=True, text=True, timeout=30
    )


def calls(tmp_path: Path) -> list[str]:
    path = tmp_path / "calls"
    if not path.exists():
        return []
    return [line.removeprefix("-m src.orchestrator ").removesuffix(" --config config/settings.yaml")
            for line in path.read_text().splitlines()]


@pytest.mark.parametrize("command, expected", [
    ("play", "--play"),
    ('"play:media_player.a,media_player.b"', "--play --entities media_player.a,media_player.b"),
    ("prepare", "--prepare --budget-minutes 75"),
    ("prepare:40", "--prepare --budget-minutes 40"),
    ("radio_record", "--radio-record --sources franceinfo"),
    ("radio_record:eco,sport", "--radio-record --sources eco,sport"),
    ("radio_play:media_player.a", "--radio-play --entities media_player.a --sources franceinfo"),
    ("radio_play:media_player.a:franceinfo,eco", "--radio-play --entities media_player.a --sources franceinfo,eco"),
])
def test_each_stdin_command_calls_the_orchestrator(tmp_path, command, expected):
    result = run_addon(tmp_path, f"{command}\n")

    assert result.returncode == 0, result.stderr
    assert calls(tmp_path) == [expected]


def test_an_unknown_command_is_reported_and_ignored(tmp_path):
    result = run_addon(tmp_path, "dance\nprepare\n")

    assert "Unknown command: dance" in result.stdout
    assert calls(tmp_path) == ["--prepare --budget-minutes 75"]


def test_the_generated_settings_load(tmp_path):
    run_addon(tmp_path, "")

    path = tmp_path / "app" / "config" / "settings.yaml"
    settings = load_config(path)
    assert settings.weather.city == "Testville"
    assert settings.publisher.ha_media_dir == str(tmp_path / "media")
    assert len(settings.sources) == len(yaml.safe_load(path.read_text())["sources"]) > 0
