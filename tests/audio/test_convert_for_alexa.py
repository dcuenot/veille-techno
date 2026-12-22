"""convert_for_alexa on real audio: the chunks are short enough and lose nothing."""
import shutil
import subprocess
from pathlib import Path

import pytest

from src.audio import polly

pytestmark = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg is required")


def tone(path: Path, seconds: float) -> Path:
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}", str(path)],
        check=True,
    )
    return path


def duration(path: Path) -> float:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "default=noprint_wrappers=1:nokey=1", str(path)],
        capture_output=True, text=True, check=True,
    )
    return float(out.stdout)


def test_a_short_file_gives_one_chunk(tmp_path):
    chunks = polly.convert_for_alexa(tone(tmp_path / "b.mp3", 3))

    assert [c.name for c in chunks] == ["b.alexa.mp3"]
    assert duration(chunks[0]) == pytest.approx(3, abs=0.3)


def test_a_long_file_is_split_without_loss(tmp_path, monkeypatch):
    monkeypatch.setattr(polly, "ALEXA_MAX_DURATION_S", 4)

    chunks = polly.convert_for_alexa(tone(tmp_path / "b.mp3", 10))

    assert [c.name for c in chunks] == ["b.alexa-1.mp3", "b.alexa-2.mp3", "b.alexa-3.mp3"]
    assert all(duration(c) <= 4.3 for c in chunks)
    assert sum(map(duration, chunks)) == pytest.approx(10, abs=0.6)
    assert not (tmp_path / "b.alexa.mp3").exists()
