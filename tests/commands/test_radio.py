from unittest.mock import patch

import pytest

from src.commands.radio import radio_record
from src.radio.slots import Slot


def test_a_record_command_outside_a_slot_is_notified(make_settings, tmp_path):
    with patch("src.commands.radio.load_config", return_value=make_settings()), \
            patch("src.commands.radio.ha_publisher") as publisher_cls, \
            patch("src.commands.radio.slot_for", return_value=None):
        radio_record(tmp_path / "settings.yaml")

    publisher_cls.return_value.notify_failure.assert_called_once()


@pytest.mark.parametrize("source, recorder", [("franceinfo", "record_journal"), ("eco", "record_podcast")])
def test_a_failed_recording_is_notified(make_settings, tmp_path, source, recorder):
    with patch("src.commands.radio.load_config", return_value=make_settings()), \
            patch("src.commands.radio.ha_publisher") as publisher_cls, \
            patch("src.commands.radio.slot_for", return_value=Slot("0800", 700)), \
            patch(f"src.commands.radio.{recorder}", side_effect=RuntimeError("boom")):
        radio_record(tmp_path / "settings.yaml", source)

    publisher_cls.return_value.notify_failure.assert_called_once()
