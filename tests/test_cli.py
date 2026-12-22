from pathlib import Path
from unittest.mock import patch

from src.__main__ import main


def test_play_splits_the_entities():
    with patch("src.__main__.play_briefing") as play:
        main(["--options", "o.json", "play", "--entities", "media_player.a, media_player.b"])

    play.assert_called_once_with(Path("o.json"), entities=("media_player.a", "media_player.b"))


def test_radio_record_records_each_source_in_order():
    with patch("src.__main__.radio_record") as record:
        main(["--options", "o.json", "radio-record", "--sources", "eco,sport"])

    assert [c.args[1] for c in record.call_args_list] == ["eco", "sport"]


def test_prepare_takes_a_budget():
    with patch("src.__main__.run_pipeline") as prepare:
        main(["--options", "o.json", "prepare", "--budget-minutes", "40"])

    prepare.assert_called_once_with(Path("o.json"), budget_min=40.0)
