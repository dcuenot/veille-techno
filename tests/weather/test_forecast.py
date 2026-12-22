from unittest.mock import MagicMock, patch

import pytest
import requests

from src.weather.forecast import WeatherData, fetch_weather

SAMPLE_RESPONSE = {
    "weather": [{"description": "ciel degagé", "id": 800}],
    "main": {"temp": 12.5, "temp_min": 8.0, "temp_max": 16.0},
    "name": "Paris",
}

@patch("src.weather.forecast.requests.get")
def test_fetch_weather_returns_data(mock_get: MagicMock):
    mock_response = MagicMock()
    mock_response.status_code = 200
    mock_response.json.return_value = SAMPLE_RESPONSE
    mock_get.return_value = mock_response

    result = fetch_weather(lat=48.8566, lon=2.3522, api_key="test-key")

    assert isinstance(result, WeatherData)
    assert result.city == "Paris"
    assert result.temp_current == 12.5
    assert result.temp_min == 8.0
    assert result.temp_max == 16.0
    assert result.description == "ciel degagé"

@patch("src.weather.forecast.requests.get")
def test_fetch_weather_returns_none_on_error(mock_get: MagicMock):
    mock_get.side_effect = requests.exceptions.ConnectionError("API down")
    result = fetch_weather(lat=0.0, lon=0.0, api_key="test")
    assert result is None


@pytest.mark.parametrize("status", [401, None])
def test_a_failure_logs_the_reason_without_the_request_url(status, caplog):
    url = "https://api.example/weather?appid=s3cret"
    response = None if status is None else MagicMock(status_code=status)
    error = requests.exceptions.HTTPError(f"Error for url: {url}", response=response)

    with patch("src.weather.forecast.requests.get", side_effect=error):
        assert fetch_weather(lat=0.0, lon=0.0, api_key="s3cret") is None

    assert "s3cret" not in caplog.text
    assert (f"HTTP {status}" if status else "HTTPError") in caplog.text
