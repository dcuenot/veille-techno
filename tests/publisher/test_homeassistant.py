from unittest.mock import MagicMock, patch

from src.publisher.homeassistant import HomeAssistantPublisher


@patch("src.publisher.homeassistant.requests.post")
def test_notify_failure_calls_ha_api(mock_post: MagicMock):
    mock_post.return_value = MagicMock(status_code=200)
    publisher = HomeAssistantPublisher(
        ha_url="http://localhost:8123",
        ha_token="test-token",
        media_player_entities=("media_player.echo",),
    )
    publisher.notify_failure("Pipeline failed: API error")
    mock_post.assert_called_once()
    call_kwargs = mock_post.call_args
    assert "notify" in call_kwargs[0][0]


@patch("src.publisher.homeassistant.requests.post")
def test_notify_failure_handles_request_exception(mock_post: MagicMock):
    mock_post.side_effect = Exception("connection refused")
    publisher = HomeAssistantPublisher(
        ha_url="http://localhost:8123",
        ha_token="test-token",
        media_player_entities=("media_player.echo",),
    )
    # Should not raise even when requests.post raises
    publisher.notify_failure("some error")
