"""Split a recorded journal into Alexa chunks at natural pauses.

Alexa plays one <audio> clip of at most 240 s, so a journal is played as a
sequence of chunks with a short gap between them. Cutting where the speaker
pauses (the longest quiet run in the allowed window) hides that gap instead
of landing mid-word every 230 s.
"""
from __future__ import annotations

import array
import math
import subprocess
from pathlib import Path
from typing import Callable

from src.audio.polly import ALEXA_ENCODE_ARGS, ALEXA_MAX_DURATION_S

FRAME_S = 0.05
MIN_CHUNK_S = 150.0
QUIET_RATIO = 0.3  # a frame is quiet below 30 % of the median level
PCM_RATE = 8000


def quiet_runs(levels: list[float], threshold: float) -> list[tuple[int, int]]:
    """Return [start, end) frame ranges whose level stays below threshold."""
    runs: list[tuple[int, int]] = []
    start = None
    for k, level in enumerate(levels):
        if level < threshold and start is None:
            start = k
        elif level >= threshold and start is not None:
            runs.append((start, k))
            start = None
    if start is not None:
        runs.append((start, len(levels)))
    return runs


def plan_cuts(
    levels: list[float],
    frame_s: float = FRAME_S,
    max_s: float = ALEXA_MAX_DURATION_S,
    min_s: float = MIN_CHUNK_S,
    ratio: float = QUIET_RATIO,
) -> list[float]:
    """Cut times (s) so every chunk is <= max_s, each in the longest pause."""
    if not levels:
        return []
    threshold = ratio * sorted(levels)[len(levels) // 2]
    runs = quiet_runs(levels, threshold)
    duration = len(levels) * frame_s
    cuts: list[float] = []
    pos = 0.0
    while duration - pos > max_s:
        lo, hi = round((pos + min_s) / frame_s), round((pos + max_s) / frame_s)
        candidates = [(max(a, lo), min(b, hi)) for a, b in runs if b > lo and a < hi]
        if candidates:
            a, b = max(candidates, key=lambda r: (r[1] - r[0], r[0]))
            cut = round((a + b) / 2 * frame_s, 3)
        else:
            cut = round(pos + max_s, 3)
        cuts.append(cut)
        pos = cut
    return cuts


def _levels(path: Path) -> list[float]:
    """RMS level per FRAME_S frame of the file, mono at PCM_RATE."""
    pcm = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(path), "-ac", "1", "-ar", str(PCM_RATE),
         "-f", "s16le", "-"],
        capture_output=True, timeout=120, check=True,
    ).stdout
    samples = array.array("h")
    samples.frombytes(pcm[: len(pcm) // 2 * 2])
    size = int(PCM_RATE * FRAME_S)
    return [
        math.sqrt(sum(x * x for x in samples[i:i + size]) / size)
        for i in range(0, len(samples) - size + 1, size)
    ]


def split_at_pauses(
    raw: Path,
    run: Callable = subprocess.run,
    levels_of: Callable[[Path], list[float]] = _levels,
) -> list[Path]:
    """Encode raw into Alexa chunks cut at pauses; return chunk paths in order."""
    cuts = plan_cuts(levels_of(raw))
    bounds = [0.0, *cuts]
    chunks: list[Path] = []
    for i, start in enumerate(bounds):
        chunk = raw.with_name(f"{raw.stem}.alexa-{i + 1}.mp3")
        end = ["-to", f"{cuts[i]:.3f}"] if i < len(cuts) else []
        cmd = ["ffmpeg", "-y", "-v", "error", "-i", str(raw), "-ss", f"{start:.3f}", *end,
               "-map", "0:a", "-map_metadata", "-1", *ALEXA_ENCODE_ARGS, str(chunk)]
        result = run(cmd, capture_output=True, text=True, timeout=120)
        if result.returncode != 0:
            raise RuntimeError(f"ffmpeg split failed for chunk {i + 1}: {result.stderr}")
        chunks.append(chunk)
    return chunks
