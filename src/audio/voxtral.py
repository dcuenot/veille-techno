"""Voxtral speech from the self-hosted server on the VPS (tailnet only).

The VPS is CPU-only and runs about 3.5 times slower than real time, so the
caller gives a time budget and falls back to Polly when it cannot be met.
"""
from __future__ import annotations

import io
import logging
import re
import time
import wave
from pathlib import Path
from typing import Callable

import requests

from src.editor.briefing import BriefingSegment

logger = logging.getLogger(__name__)

SENTENCE_PAUSE_S = 0.4
SEGMENT_PAUSE_S = 1.2
SPOKEN_CHARS_PER_S = 15
REALTIME_FACTOR = 3.5
REQUEST_TIMEOUT_S = 300


class VoxtralUnavailable(RuntimeError):
    """The server cannot deliver the briefing in time."""


def speech_plan(segments: list[BriefingSegment]) -> list[tuple[str, float]]:
    """(sentence, pause after it). Long inputs make the model babble."""
    plan: list[tuple[str, float]] = []
    for segment in segments:
        sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", segment.text) if s.strip()]
        for index, sentence in enumerate(sentences):
            last = index == len(sentences) - 1
            plan.append((sentence, SEGMENT_PAUSE_S if last else SENTENCE_PAUSE_S))
    return plan


def fetch_speech(url: str, voice: str, text: str) -> bytes:
    response = requests.post(
        f"{url.rstrip('/')}/v1/audio/speech",
        json={"input": text, "voice": voice, "response_format": "wav"},
        timeout=(10, REQUEST_TIMEOUT_S),
    )
    response.raise_for_status()
    return response.content


class VoxtralTTS:
    def __init__(
        self,
        url: str,
        voice: str,
        output_dir: str | Path,
        fetch: Callable[[str, str, str], bytes] = fetch_speech,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.url = url
        self.voice = voice
        self.output_dir = Path(output_dir)
        self.fetch = fetch
        self.clock = clock

    def synthesize(self, segments: list[BriefingSegment], filename: str, budget_s: float) -> Path:
        plan = speech_plan(segments)
        if not plan:
            raise VoxtralUnavailable("empty briefing")
        estimate = sum(len(text) for text, _ in plan) / SPOKEN_CHARS_PER_S * REALTIME_FACTOR
        if estimate > budget_s:
            raise VoxtralUnavailable(f"needs about {estimate:.0f}s, only {budget_s:.0f}s available")

        deadline = self.clock() + budget_s
        frames: list[bytes] = []
        params = None
        for number, (text, pause) in enumerate(plan, start=1):
            if self.clock() > deadline:
                raise VoxtralUnavailable(f"deadline passed at sentence {number}/{len(plan)}")
            try:
                with wave.open(io.BytesIO(self.fetch(self.url, self.voice, text))) as clip:
                    params = clip.getparams()
                    frames.append(clip.readframes(clip.getnframes()))
            except (OSError, EOFError, wave.Error, requests.RequestException) as error:
                raise VoxtralUnavailable(f"sentence {number}/{len(plan)}: {error}") from error
            silence = int(pause * params.framerate) * params.sampwidth * params.nchannels
            frames.append(b"\x00" * silence)
            logger.info("Sentence %d/%d synthesized", number, len(plan))

        self.output_dir.mkdir(parents=True, exist_ok=True)
        path = self.output_dir / f"{filename}.wav"
        with wave.open(str(path), "wb") as out:
            out.setparams(params)
            out.writeframes(b"".join(frames))
        return path
