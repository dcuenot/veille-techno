from unittest.mock import MagicMock, patch

import pytest
import requests

from src.commands import check
from src.config import PublisherConfig, Secrets


def run(make_settings, tmp_path, settings=None, **failures):
    """Run check with every service faked; `failures` maps a probe to the error it raises."""
    probes = ["_weather", "_sources", "_subscription", "_api", "_polly", "_s3", "_voxtral", "_gemini"]
    fakes = {name: MagicMock(return_value="ok", side_effect=failures.get(name)) for name in probes}
    with patch.object(check, "load_config", return_value=settings or make_settings()), \
            patch.object(check, "ha_publisher") as publisher_cls, patch.multiple(check, **fakes):
        check.run_check(tmp_path / "options.json")
    title, message = publisher_cls.return_value.notify.call_args.args
    assert title == check.TITLE
    return message, fakes


def test_each_configured_service_is_tried_and_reported(make_settings, tmp_path):
    message, fakes = run(make_settings, tmp_path, _s3=RuntimeError("lecture publique refusée"))

    assert "❌ S3 : lecture publique refusée" in message
    assert "✅ Home Assistant" in message and "✅ Polly" in message
    fakes["_api"].assert_called_once()
    fakes["_subscription"].assert_not_called()  # no token
    fakes["_voxtral"].assert_not_called()  # no server
    fakes["_gemini"].assert_not_called()  # no key


def test_a_request_error_is_reported_without_its_url(make_settings, tmp_path):
    error = requests.ConnectionError("https://x?appid=s3cret")

    message, _ = run(make_settings, tmp_path, _weather=error)

    assert "❌ Météo : ConnectionError" in message
    assert "s3cret" not in message


def test_no_claude_access_is_an_error(make_settings, tmp_path):
    message, _ = run(make_settings, tmp_path, settings=make_settings(secrets=Secrets()))

    assert "❌ Claude" in message


@pytest.mark.parametrize("status, expected", [(200, None), (403, "HTTP 403")])
def test_the_s3_probe_reads_back_without_credentials_and_cleans_up(make_settings, status, expected):
    settings = make_settings(publisher=PublisherConfig(ha_media_dir="m", s3_bucket="b"))
    url = "https://b.s3.x.amazonaws.com/veille-techno/check-abc.mp3"
    with patch.object(check, "upload_to_s3", return_value=url), patch.object(check, "boto3") as boto, \
            patch.object(check.requests, "get", return_value=MagicMock(status_code=status)):
        if expected:
            with pytest.raises(RuntimeError, match=expected):
                check._s3(settings)
        else:
            assert check._s3(settings) == "b"

    boto.client.return_value.delete_object.assert_called_once_with(Bucket="b", Key="veille-techno/check-abc.mp3")
