"""Voxtral speech from the self-hosted server on the VPS (tailnet only).

The VPS is CPU-only and runs about 3.5 times slower than real time, so the
caller gives a time budget and falls back to Polly when it cannot be met.
"""
from __future__ import annotations

import array
import io
import logging
import difflib
import re
import time
from urllib.parse import urlsplit, urlunsplit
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
MIN_SENTENCE_CHARS = 40  # shorter inputs make the model babble, so they are joined
SPEECH_THRESHOLD = 0.1  # share of the clip peak below which audio is trimmed noise
CLIP_MARGIN_S = 0.1
MAX_ATTEMPTS = 3
CHECK_PORT = 8809  # whisper server next to the voice server
MIN_WORD_SIMILARITY = 0.7
SAME_WORD = 0.6  # spelling similarity above which the checker is taken to mean the same word
SWALLOWED_WORDS = 2


class VoxtralUnavailable(RuntimeError):
    """The server cannot deliver the briefing in time."""


def _words(text: str) -> list[str]:
    return re.findall(r"\w+", text.lower())


def _align(expected: list[str], got: list[str]) -> list[str]:
    """Replace each heard word by the expected word it is most likely a misspelling of."""
    aligned = []
    for word in got:
        close = difflib.get_close_matches(word, expected, n=1, cutoff=SAME_WORD)
        aligned.append(close[0] if close else word)
    return aligned


def reads_as(text: str, heard: str) -> bool:
    """True when the transcript matches the text, with no stray or swallowed words at the ends."""
    expected, got = _words(text), _align(_words(text), _words(heard))
    matcher = difflib.SequenceMatcher(None, expected, got, autojunk=False)
    if matcher.ratio() < MIN_WORD_SIMILARITY:
        return False
    ops = matcher.get_opcodes()
    for tag, i1, i2, j1, j2 in (ops[0], ops[-1]):
        if tag == "insert" or (tag == "delete" and i2 - i1 >= SWALLOWED_WORDS):
            return False
    return True


def check_url(url: str) -> str:
    """Whisper checker: same host as the voice server, its own port."""
    parts = urlsplit(url)
    return urlunsplit((parts.scheme, f"{parts.hostname}:{CHECK_PORT}", "", "", ""))


def transcriber(url: str) -> Callable[[bytes], str]:
    def transcribe(wav: bytes) -> str:
        response = requests.post(
            f"{url.rstrip('/')}/inference",
            files={"file": ("clip.wav", wav, "audio/wav")},
            data={"response_format": "json"},
            timeout=(10, 60),
        )
        response.raise_for_status()
        return response.json()["text"]
    return transcribe


def max_clip_seconds(text: str) -> float:
    """Longest believable audio for a text; beyond it the model is babbling."""
    return 1.5 + len(text) / SPOKEN_CHARS_PER_S * 1.6


def _join_short(sentences: list[str]) -> list[str]:
    """Join sentences under MIN_SENTENCE_CHARS with their neighbour."""
    joined: list[str] = []
    carry = ""
    for sentence in sentences:
        text = f"{carry} {sentence}".strip()
        if len(text) < MIN_SENTENCE_CHARS:
            carry = text
        else:
            joined.append(text)
            carry = ""
    if carry:
        if joined:
            joined[-1] = f"{joined[-1]} {carry}"
        else:
            joined.append(carry)
    return joined


def speech_plan(segments: list[BriefingSegment]) -> list[tuple[str, float]]:
    """(sentence, pause after it). Long inputs make the model babble."""
    plan: list[tuple[str, float]] = []
    for segment in segments:
        sentences = _join_short([s.strip() for s in re.split(r"(?<=[.!?])\s+", segment.text) if s.strip()])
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


def _trim(samples: array.array, rate: int) -> array.array:
    """Drop the faint noise (breaths, clicks) before and after the speech."""
    if not samples:
        return samples
    limit = SPEECH_THRESHOLD * max(abs(x) for x in samples)
    loud = [i for i, x in enumerate(samples) if abs(x) >= limit]
    margin = int(CLIP_MARGIN_S * rate)
    return samples[max(loud[0] - margin, 0):loud[-1] + margin + 1]


class VoxtralTTS:
    def __init__(
        self,
        url: str,
        voice: str,
        output_dir: str | Path,
        fetch: Callable[[str, str, str], bytes] = fetch_speech,
        clock: Callable[[], float] = time.monotonic,
        transcribe: Callable[[bytes], str] | None = None,
    ) -> None:
        self.url = url
        self.voice = voice
        self.output_dir = Path(output_dir)
        self.fetch = fetch
        self.clock = clock
        self.transcribe = transcribe
        self.last_heard = ""

    def _clip(self, text: str):
        """Best of up to MAX_ATTEMPTS clips: reads as its text, not too long, then shortest."""
        limit_s = max_clip_seconds(text)
        best = None
        for attempt in range(MAX_ATTEMPTS):
            raw = self.fetch(self.url, self.voice, text)
            with wave.open(io.BytesIO(raw)) as clip:
                params = clip.getparams()
                samples = array.array("h", clip.readframes(clip.getnframes()))
            samples = _trim(samples, params.framerate)
            too_long = len(samples) / params.framerate > limit_s
            ok = self._reads_well(text, raw)
            rank = (not ok, too_long, len(samples))
            if best is None or rank < best[0]:
                best = (rank, params, samples)
            if ok and not too_long:
                break
            logger.warning("Clip of %.1fs rejected (reads well: %s, too long: %s), attempt %d: %r",
                           len(samples) / params.framerate, ok, too_long, attempt + 1, self.last_heard)
        _, params, samples = best
        return params, samples[: int(limit_s * params.framerate)]

    def _reads_well(self, text: str, wav: bytes) -> bool:
        """Whisper check; an unreachable checker never stops the briefing."""
        if self.transcribe is None:
            return True
        try:
            self.last_heard = self.transcribe(wav)
            return reads_as(text, self.last_heard)
        except (OSError, ValueError, KeyError, requests.RequestException) as error:
            logger.warning("Clip checker unavailable, going on without it: %s", error)
            self.transcribe = None
            return True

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
                params, samples = self._clip(text)
            except (OSError, EOFError, wave.Error, requests.RequestException) as error:
                raise VoxtralUnavailable(f"sentence {number}/{len(plan)}: {error}") from error
            frames.append(samples.tobytes())
            silence = int(pause * params.framerate) * params.sampwidth * params.nchannels
            frames.append(b"\x00" * silence)
            logger.info("Sentence %d/%d synthesized", number, len(plan))

        self.output_dir.mkdir(parents=True, exist_ok=True)
        path = self.output_dir / f"{filename}.wav"
        with wave.open(str(path), "wb") as out:
            out.setparams(params)
            out.writeframes(b"".join(frames))
        return path
