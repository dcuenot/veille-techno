import json
from pathlib import Path

import pytest

from src import files


def test_a_failed_write_leaves_the_previous_content(tmp_path: Path, monkeypatch):
    path = tmp_path / "m.json"
    files.write_json_atomic(path, {"v": 1})

    def crash(*_):
        raise OSError("disk full")

    monkeypatch.setattr(files.os, "replace", crash)
    with pytest.raises(OSError):
        files.write_json_atomic(path, {"v": 2})

    assert json.loads(path.read_text()) == {"v": 1}
