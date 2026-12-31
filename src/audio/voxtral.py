"""Voxtral speech from the self-hosted server on the VPS (tailnet only).

The VPS is CPU-only and runs about 3.5 times slower than real time, so the
caller gives a time budget and falls back to Polly when it cannot be met.
"""
from __future__ import annotations

import array
import difflib
import io
import logging
import re
import time
import wave
from pathlib import Path
from typing import Callable, NamedTuple
from urllib.parse import urlsplit, urlunsplit

import requests

from src.editor.briefing import BriefingSegment, section_pause_after

logger = logging.getLogger(__name__)

SENTENCE_PAUSE_S = 0.4
SEGMENT_PAUSE_S = 1.2
SECTION_PAUSE_S = 2.0
SPOKEN_CHARS_PER_S = 15
REALTIME_FACTOR = 3.5
REQUEST_TIMEOUT_S = 300
MIN_SENTENCE_CHARS = 40  # shorter inputs make the model babble, so they are joined
SPEECH_THRESHOLD = 0.1  # share of the clip peak below which audio is trimmed noise
CLIP_MARGIN_S = 0.1
MAX_ATTEMPTS = 3
CHECK_PORT = 8809  # whisper server next to the voice server
MIN_BLOCK = 4  # letters in a row to count as a real match
MIN_SIMILARITY = 0.8
MIN_EXTRA = 3  # letters heard outside the sentence before they are cut off
MAX_MISSING = 8  # letters of the sentence that may be missing at either end
MIN_HEAD = 6  # letters that open a sentence
NUMBER_WORDS = 3  # a figure among the first words is written too many ways to compare
MIN_HEAD_SIMILARITY = 0.7  # the voice swallows or garbles openings more than anything else
HEAD_SLACK = 2  # letters by which the opening may be shifted in what was heard
MAX_OPENING_ATTEMPTS = 2  # a name the checker always spells its own way must not cost more
MIN_GAP_S = 0.3  # a pause this long may separate the sentence from a noise the voice added
MAX_STRAY_S = 2.5  # longer than this after a pause is taken to be speech
END_LETTERS = 6  # letters that close a sentence
END_SIMILARITY = 0.8
SNAP_S = 0.3  # a cut moves to the quietest point this close to the checker's timestamp


class VoxtralUnavailable(RuntimeError):
    """The server cannot deliver the briefing in time."""


class Match(NamedTuple):
    ok: bool
    start: float | None = None  # where the sentence starts, when something precedes it
    end: float | None = None  # where it ends, when something follows it
    opening: bool = True  # its first letters were heard


def _squash(text: str) -> str:
    return "".join(re.findall(r"\w", text.lower()))


def _opening_heard(text: str, spoken: str, heard: str, start: int) -> bool:
    """Whether the sentence's first letters are where the sentence begins in `heard`."""
    if any(re.search(r"\d", word) for words in (text, spoken) for word in words.split()[:NUMBER_WORDS]):
        return True
    head = _squash(text)[:MIN_HEAD]
    return any(
        difflib.SequenceMatcher(None, head, heard[at:at + len(head)], autojunk=False).ratio()
        >= MIN_HEAD_SIMILARITY
        for at in range(max(start - HEAD_SLACK, 0), start + HEAD_SLACK + 1)
    )


def match_speech(text: str, tokens: list[tuple[str, float, float]]) -> Match:
    """Locate the sentence inside what the checker heard, letter by letter."""
    expected = _squash(text)
    heard, owner = "", []
    for index, (token, _, _) in enumerate(tokens):
        letters = _squash(token)
        heard += letters
        owner += [index] * len(letters)
    matcher = difflib.SequenceMatcher(None, expected, heard, autojunk=False)
    blocks = [m for m in matcher.get_matching_blocks() if m.size >= min(MIN_BLOCK, len(expected))]
    if not blocks:
        return Match(False, opening=False)
    first, last = blocks[0], blocks[-1]
    head_missing = first.a - first.b
    tail_expected = len(expected) - (last.a + last.size)
    tail_missing = tail_expected - (len(heard) - (last.b + last.size))
    start = max(first.b - first.a, 0)
    end = min(last.b + last.size + tail_expected, len(heard))
    body = difflib.SequenceMatcher(None, expected, heard[start:end], autojunk=False)
    opening = _opening_heard(text, "".join(token for token, _, _ in tokens), heard, start)
    ok = body.ratio() >= MIN_SIMILARITY and max(head_missing, tail_missing) <= MAX_MISSING
    return Match(
        ok,
        tokens[owner[start]][1] if start >= MIN_EXTRA else None,
        tokens[owner[end - 1]][2] if len(heard) - end >= MIN_EXTRA else None,
        opening,
    )


def says_it_all(text: str, heard: str) -> bool:
    """Whether what was heard holds the whole sentence, down to its last letters."""
    expected, heard = _squash(text), _squash(heard)
    end = expected[-END_LETTERS:]
    return (
        len(heard) >= len(expected) - MIN_EXTRA + 1
        and difflib.SequenceMatcher(None, expected, heard, autojunk=False).ratio() >= MIN_SIMILARITY
        and difflib.SequenceMatcher(None, end, heard[-len(end):], autojunk=False).ratio() >= END_SIMILARITY
    )


def _pauses(samples: array.array, rate: int) -> list[tuple[int, int]]:
    """(start, end) in samples of the pauses that have sound on both sides, last first."""
    frame = int(0.02 * rate)
    limit = SPEECH_THRESHOLD * max(abs(x) for x in samples)
    loud = [i for i in range(0, len(samples), frame) if max(map(abs, samples[i:i + frame])) >= limit]
    return [
        (before + frame, after)
        for before, after in reversed(list(zip(loud, loud[1:], strict=False)))
        if after - before - frame >= MIN_GAP_S * rate
    ]


def _wav_bytes(samples: array.array, params: wave._wave_params) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as out:
        out.setparams(params)
        out.writeframes(samples.tobytes())
    return buffer.getvalue()


def check_url(url: str) -> str:
    """Whisper checker: same host as the voice server, its own port."""
    parts = urlsplit(url)
    return urlunsplit((parts.scheme, f"{parts.hostname}:{CHECK_PORT}", "", "", ""))


def transcriber(url: str) -> Callable[[bytes], list[tuple[str, float, float]]]:
    def transcribe(wav: bytes) -> list[tuple[str, float, float]]:
        response = requests.post(
            f"{url.rstrip('/')}/inference",
            files={"file": ("clip.wav", wav, "audio/wav")},
            data={"response_format": "json"},
            timeout=(10, 60),
        )
        response.raise_for_status()
        return [
            (token["text"], token["t0"] / 1000, token["t1"] / 1000)
            for segment in response.json()["segments"] for token in segment["tokens"]
        ]
    return transcribe


def max_clip_seconds(text: str) -> float:
    """Longest believable audio for a text; beyond it the model is babbling."""
    return 1.5 + len(text) / SPOKEN_CHARS_PER_S * 1.6


def min_clip_seconds(text: str) -> float:
    """Shortest believable audio for a text; below it the words are not there."""
    return len(text) / SPOKEN_CHARS_PER_S * 0.3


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
    for number, segment in enumerate(segments):
        closing = SECTION_PAUSE_S if section_pause_after(segments, number) else SEGMENT_PAUSE_S
        sentences = _join_short([s.strip() for s in re.split(r"(?<=[.!?])\s+", segment.text) if s.strip()])
        for index, sentence in enumerate(sentences):
            last = index == len(sentences) - 1
            plan.append((sentence, closing if last else SENTENCE_PAUSE_S))
    return plan


def fetch_speech(url: str, voice: str, text: str, timeout_s: float = REQUEST_TIMEOUT_S) -> bytes:
    response = requests.post(
        f"{url.rstrip('/')}/v1/audio/speech",
        json={"input": text, "voice": voice, "response_format": "wav"},
        timeout=(min(10, timeout_s), timeout_s),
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


def _snap(samples: array.array, rate: int, seconds: float) -> int:
    """Quietest 20 ms near the given time, closest first, as a sample index."""
    frame = int(0.02 * rate)
    target = min(int(seconds * rate), len(samples))
    low, high = max(target - int(SNAP_S * rate), 0), min(target + int(SNAP_S * rate), len(samples))
    starts = range(low, max(high - frame, low) + 1, frame)
    return min(starts, key=lambda i: (sum(abs(x) for x in samples[i:i + frame]), abs(i - target)), default=target)


class VoxtralTTS:
    def __init__(
        self,
        url: str,
        voice: str,
        output_dir: str | Path,
        fetch: Callable[[str, str, str, float], bytes] = fetch_speech,
        clock: Callable[[], float] = time.monotonic,
        transcribe: Callable[[bytes], list] | None = None,
    ) -> None:
        self.url = url
        self.voice = voice
        self.output_dir = Path(output_dir)
        self.fetch = fetch
        self.clock = clock
        self.transcribe = transcribe
        self.misread: list[str] = []

    def _clip(self, text: str, deadline: float):
        """Best of up to MAX_ATTEMPTS clips: reads as its text, opening included, not too long,
        then shortest.

        Silent clips are never kept, and no request may run past the deadline.
        """
        limit_s = max_clip_seconds(text)
        best = None
        for attempt in range(MAX_ATTEMPTS):
            remaining = deadline - self.clock()
            if remaining <= 0:
                if best is None:
                    raise VoxtralUnavailable("deadline passed")
                break  # an imperfect clip beats losing the whole briefing
            try:
                raw = self.fetch(self.url, self.voice, text, min(remaining, REQUEST_TIMEOUT_S))
            except requests.RequestException:
                if best is None:
                    raise
                break
            with wave.open(io.BytesIO(raw)) as clip:
                params = clip.getparams()
                samples = array.array("h", clip.readframes(clip.getnframes()))
            match, heard = self._check(text, raw)
            rate = params.framerate
            end = _snap(samples, rate, match.end) if match.end is not None else len(samples)
            start = _snap(samples, rate, match.start) if match.start is not None else 0
            samples = _trim(samples[start:end], rate)
            if not any(samples):
                logger.warning("Silent clip, attempt %d: %r", attempt + 1, text)
                continue
            samples = self._drop_stray_tail(text, samples, params)
            too_long = len(samples) / rate > limit_s
            too_short = len(samples) / rate < min_clip_seconds(text)
            # A clip that lost its opening is also the shortest: it must not win on length.
            rank = (too_short, not match.ok, too_long, not match.opening, len(samples))
            if best is None or rank < best[0]:
                best = (rank, params, samples)
            if match.ok and not too_long and (match.opening or attempt + 1 >= MAX_OPENING_ATTEMPTS):
                break
            logger.warning("Clip of %.1fs rejected (reads well: %s, opening: %s, too long: %s), attempt %d: %r",
                           len(samples) / rate, match.ok, match.opening, too_long, attempt + 1, heard)
        if best is None:
            raise VoxtralUnavailable(f"only silence for {text!r}")
        rank, params, samples = best
        if rank[0] or rank[1] or rank[3]:
            self.misread.append(text)
        return params, samples[: int(limit_s * params.framerate)]

    def _drop_stray_tail(self, text: str, samples: array.array, params: wave._wave_params) -> array.array:
        """Cut what follows a pause when the sentence is already complete before it.

        The voice sometimes adds a noise there, which the checker leaves out when it hears
        the whole clip. Nothing is cut unless the part kept reads as the whole sentence.
        """
        rate = params.framerate
        length, kept = len(samples), samples
        # A noise may hold a pause of its own, so the earlier ones are tried too.
        for start, end in _pauses(samples, rate):
            if self.transcribe is None or length - end > MAX_STRAY_S * rate:
                break
            head = samples[: start + int(CLIP_MARGIN_S * rate)]
            match, heard = self._check(text, _wav_bytes(head, params))
            if match.ok and says_it_all(text, heard):
                kept = head
        if len(kept) < length:
            logger.info("Cut %.1fs of stray sound after: %r", (length - len(kept)) / rate, text)
        return kept

    def _check(self, text: str, wav: bytes) -> tuple[Match, str]:
        """Whisper check; an unreachable checker never stops the briefing."""
        if self.transcribe is None:
            return Match(True), ""
        try:
            tokens = self.transcribe(wav)
            return match_speech(text, tokens), "".join(token for token, _, _ in tokens)
        except (OSError, ValueError, KeyError, IndexError, TypeError, AttributeError,
                requests.RequestException) as error:
            logger.warning("Clip checker unavailable, going on without it: %s", error)
            self.transcribe = None
            return Match(True), ""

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
        self.misread = []
        for number, (text, pause) in enumerate(plan, start=1):
            try:
                params, samples = self._clip(text, deadline)
            except (VoxtralUnavailable, OSError, EOFError, wave.Error, requests.RequestException) as error:
                raise VoxtralUnavailable(f"sentence {number}/{len(plan)}: {error}") from error
            frames.append(samples.tobytes())
            silence = int(pause * params.framerate) * params.sampwidth * params.nchannels
            frames.append(b"\x00" * silence)
            logger.info("Sentence %d/%d synthesized", number, len(plan))

        if self.misread:
            logger.warning("%d sentence(s) may be misread: %s", len(self.misread), self.misread)
        self.output_dir.mkdir(parents=True, exist_ok=True)
        path = self.output_dir / f"{filename}.wav"
        with wave.open(str(path), "wb") as out:
            out.setparams(params)
            out.writeframes(b"".join(frames))
        return path
