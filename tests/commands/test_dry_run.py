from unittest.mock import patch

from src.commands.dry_run import run_dry_run
from src.config import Secrets


@patch("src.commands.dry_run.fetch_weather")
@patch("src.commands.dry_run.load_config")
def test_dry_run_reports_missing_keys(mock_load_config, mock_weather, tmp_path, make_settings, caplog):
    caplog.set_level("INFO")
    mock_load_config.return_value = make_settings(secrets=Secrets())
    mock_weather.return_value = None  # weather fails

    run_dry_run(config_path=tmp_path / "settings.yaml")

    for expected in ("ANTHROPIC_API_KEY not set", "OWM_API_KEY not set", "HA_TOKEN not set", "Weather API failed"):
        assert expected in caplog.text
    assert "Dry run FAILED" in caplog.text


@patch("src.commands.dry_run.fetch_weather")
@patch("src.commands.dry_run.load_config")
def test_dry_run_all_ok(mock_load_config, mock_weather, tmp_path, make_settings, caplog):
    caplog.set_level("INFO")
    from src.weather.forecast import WeatherData
    mock_load_config.return_value = make_settings(
        secrets=Secrets(anthropic_api_key="key", owm_api_key="key", ha_token="key")
    )
    mock_weather.return_value = WeatherData(
        city="Test", description="clair", temp_current=12.0, temp_min=8.0, temp_max=16.0
    )

    run_dry_run(config_path=tmp_path / "settings.yaml")

    assert "Dry run OK" in caplog.text
