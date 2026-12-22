"""Split a recorded journal into Alexa chunks at natural pauses.

Alexa plays one <audio> clip of at most 240 s, so a journal is played as a
sequence of chunks with a short gap between them. Cutting where the speaker
pauses (the longest quiet run in the allowed window) hides that gap instead
of landing mid-word every 230 s.

The recording window is longer than the journal (it must cover the longest
one), so the journal end is the longest clear pause in the last part of the
recording; the last chunk stops there and always fades out.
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
END_SEARCH_RATIO = 0.2  # journal end is looked for in the last 20 % (hour: 560-700 s)
END_MIN_PAUSE_S = 0.8  # longer than pauses between sentences (<= 0.6 s measured)
FADE_S = 3
# The franceinfo stream plays quieter than the briefing (about -19 LUFS against
# -17): +7 dB (louder than the briefing, on request), a limiter holding peaks at -1.5 dBFS.
GAIN_FILTER = "volume=7dB,alimiter=limit=0.84:level=false"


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


def _threshold(levels: list[float], ratio: float) -> float:
    return ratio * sorted(levels)[len(levels) // 2]


def plan_end(
    levels: list[float],
    frame_s: float = FRAME_S,
    search_ratio: float = END_SEARCH_RATIO,
    min_pause_s: float = END_MIN_PAUSE_S,
    ratio: float = QUIET_RATIO,
) -> float | None:
    """Time (s) where the journal ends, or None when no clear pause is found."""
    if not levels:
        return None
    lo = round(len(levels) * (1 - search_ratio))
    runs = [(max(a, lo), b) for a, b in quiet_runs(levels, _threshold(levels, ratio)) if b > lo]
    if not runs:
        return None
    a, b = max(runs, key=lambda r: (r[1] - r[0], r[0]))
    if (b - a) * frame_s < min_pause_s:
        return None
    return round((a + b) / 2 * frame_s, 3)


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
    runs = quiet_runs(levels, _threshold(levels, ratio))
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
    trim_end: bool = False,
    filters: str = GAIN_FILTER,
) -> list[Path]:
    """Encode raw into Alexa chunks cut at pauses; return chunk paths in order.

    The last chunk fades out. With trim_end it stops at the detected journal
    end; off by default since it cut an interview answer (2026-12-03 15h).
    """
    levels = levels_of(raw)
    full = round(len(levels) * FRAME_S, 3)
    end = (plan_end(levels) or full) if trim_end else full
    cuts = plan_cuts(levels[: round(end / FRAME_S)])
    bounds = [0.0, *cuts, end]
    chunks: list[Path] = []
    for i, (start, stop) in enumerate(zip(bounds, bounds[1:], strict=False)):
        chunk = raw.with_name(f"{raw.stem}.alexa-{i + 1}.mp3")
        is_last = i == len(bounds) - 2
        chain = filters
        if is_last:
            chain += f",afade=t=out:st={max(stop - start - FADE_S, 0):.3f}:d={FADE_S}"
        # Input seeking: timestamps restart at 0 for each chunk (the fade
        # offset is relative to the chunk, not to the raw recording).
        cmd = ["ffmpeg", "-y", "-v", "error",
               "-ss", f"{start:.3f}", "-to", f"{stop:.3f}", "-i", str(raw),
               "-map", "0:a", "-map_metadata", "-1", "-af", chain, *ALEXA_ENCODE_ARGS, str(chunk)]
        result = run(cmd, capture_output=True, text=True, timeout=120)
        if result.returncode != 0:
            raise RuntimeError(f"ffmpeg split failed for chunk {i + 1}: {result.stderr}")
        chunks.append(chunk)
    return chunks
