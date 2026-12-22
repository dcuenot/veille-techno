"""Polly parts joined end to end decode to their total length, on real audio."""
import shutil
import subprocess
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

import pytest

from src.audio.polly import PollyTTS
from src.radio.split import split_at_pauses

pytestmark = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg is required")


def tone(path: Path, seconds: float) -> bytes:
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}", str(path)],
        check=True,
    )
    return path.read_bytes()


def decoded_seconds(path: Path) -> float:
    pcm = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(path), "-ac", "1", "-ar", "8000", "-f", "s16le", "-"],
        capture_output=True, check=True,
    ).stdout
    return len(pcm) / 16000


def test_joined_parts_keep_their_length_through_the_alexa_split(tmp_path):
    parts = [tone(tmp_path / "1.mp3", 3), tone(tmp_path / "2.mp3", 4)]
    with patch("src.audio.polly.boto3.client") as client, \
            patch("src.audio.polly.chunk_ssml", return_value=["a", "b"]):
        client.return_value.synthesize_speech.side_effect = [{"AudioStream": BytesIO(p)} for p in parts]
        audio = PollyTTS(output_dir=str(tmp_path / "out")).synthesize("<speak/>", "b")

    chunks = split_at_pauses(audio, filters="anull")

    assert decoded_seconds(audio) == pytest.approx(7, abs=0.3)
    assert sum(map(decoded_seconds, chunks)) == pytest.approx(7, abs=0.4)
