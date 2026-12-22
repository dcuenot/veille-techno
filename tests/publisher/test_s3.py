from datetime import datetime, timedelta
from unittest.mock import MagicMock, patch

from src.publisher.s3 import BRIEFING_PREFIX, cleanup_s3
from src.radio.journal import S3_PREFIX as RADIO_PREFIX


def test_radio_chunks_live_under_the_public_veille_techno_prefix():
    # Only veille-techno/* is public in the bucket policy; Alexa gets 403 elsewhere.
    assert RADIO_PREFIX.startswith("veille-techno/")


def test_briefing_cleanup_never_lists_radio_chunks():
    assert not RADIO_PREFIX.startswith(BRIEFING_PREFIX)


@patch("src.publisher.s3.boto3.client")
def test_cleanup_lists_the_briefing_prefix_by_default(client):
    s3 = MagicMock()
    now = datetime(2026, 12, 3)
    s3.list_objects_v2.return_value = {"Contents": [
        {"Key": f"k{i}", "LastModified": now - timedelta(days=i)} for i in range(9)
    ]}
    client.return_value = s3

    cleanup_s3("b")

    s3.list_objects_v2.assert_called_once_with(Bucket="b", Prefix=BRIEFING_PREFIX)
    assert [c.kwargs["Key"] for c in s3.delete_object.call_args_list] == ["k7", "k8"]


@patch("src.publisher.s3.boto3.client")
def test_cleanup_keeps_whole_briefings_not_a_number_of_chunks(client):
    s3 = MagicMock()
    s3.list_objects_v2.return_value = {"Contents": [
        {"Key": f"{BRIEFING_PREFIX}2026-12-{day:02}.alexa-{n}.mp3", "LastModified": datetime(2026, 12, day, n)}
        for day in range(1, 10) for n in range(1, 10)
    ]}
    client.return_value = s3

    cleanup_s3("b")

    deleted = {c.kwargs["Key"].split(".")[0][-10:] for c in s3.delete_object.call_args_list}
    assert deleted == {"2026-12-01", "2026-12-02"}
    assert s3.delete_object.call_count == 18
