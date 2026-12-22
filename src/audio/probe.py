"""Audio file inspection."""
from __future__ import annotations

import subprocess
from pathlib import Path


def mp3_duration(path: Path) -> float:
    """Duration in seconds, as ffprobe reads it."""
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "default=noprint_wrappers=1:nokey=1", str(path)],
        capture_output=True, text=True, timeout=30,
    )
    return float(probe.stdout.strip())
