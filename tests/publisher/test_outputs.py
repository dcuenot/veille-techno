"""What leaves the add-on: calls to Home Assistant, uploads to S3."""
import re
from pathlib import Path
from unittest.mock import MagicMock, patch

import requests

from src.publisher.homeassistant import HomeAssistantPublisher
from src.publisher.s3 import upload_to_s3


def publisher(tmp_path: Path) -> HomeAssistantPublisher:
    return HomeAssistantPublisher(
        ha_media_dir=str(tmp_path), ha_url="http://ha/", ha_token="tok",
        media_player_entities=("media_player.a", "media_player.b"),
    )


@patch("src.publisher.homeassistant.requests.post")
def test_play_tts_targets_every_entity(post: MagicMock, tmp_path):
    assert publisher(tmp_path).play_tts("<audio src='u'/>") is True

    assert post.call_args.args == ("http://ha/api/services/notify/alexa_media",)
    assert post.call_args.kwargs["headers"]["Authorization"] == "Bearer tok"
    assert post.call_args.kwargs["json"] == {
        "message": "<audio src='u'/>",
        "target": ["media_player.a", "media_player.b"],
        "data": {"type": "tts"},
    }


@patch("src.publisher.homeassistant.requests.post")
def test_play_tts_survives_a_refusal(post: MagicMock, tmp_path, caplog):
    post.return_value = MagicMock(status_code=500)
    post.return_value.raise_for_status.side_effect = requests.exceptions.HTTPError()

    assert publisher(tmp_path).play_tts("hello") is False

    assert "HTTP 500" in caplog.text


@patch("src.publisher.homeassistant.requests.post")
def test_play_tts_reports_an_unreachable_home_assistant(post: MagicMock, tmp_path):
    post.side_effect = requests.exceptions.ConnectionError()

    assert publisher(tmp_path).play_tts("hello") is False


@patch("src.publisher.homeassistant.requests.post")
def test_fire_event_posts_the_payload(post: MagicMock, tmp_path):
    publisher(tmp_path).fire_event("done", {"chunks": 2})

    assert post.call_args.args == ("http://ha/api/events/done",)
    assert post.call_args.kwargs["json"] == {"chunks": 2}


@patch("src.publisher.s3.boto3.client")
def test_upload_returns_the_regional_url_of_the_uploaded_key(client: MagicMock, tmp_path):
    s3 = client.return_value
    s3.get_bucket_location.return_value = {"LocationConstraint": "eu-west-3"}
    mp3 = tmp_path / "a.mp3"
    mp3.write_bytes(b"x")

    url = upload_to_s3(mp3, "bucket")

    bucket, key = s3.upload_file.call_args.args[1:3]
    assert bucket == "bucket"
    assert re.fullmatch(r"veille-techno/a-[\w-]{22}\.mp3", key)
    assert url == f"https://bucket.s3.eu-west-3.amazonaws.com/{key}"
    assert s3.upload_file.call_args.kwargs["ExtraArgs"] == {"ContentType": "audio/mpeg"}


@patch("src.publisher.s3.boto3.client")
def test_the_same_file_never_gets_the_same_url_twice(client: MagicMock, tmp_path):
    mp3 = tmp_path / "a.mp3"
    mp3.write_bytes(b"x")

    urls = {upload_to_s3(mp3, "b", key="veille-techno/radio/x.mp3") for _ in range(2)}

    assert len(urls) == 2
