"""Gemini speech (Interactions API): the whole briefing in a few long requests."""
from __future__ import annotations

import base64
import io
import logging
import time
import wave
from pathlib import Path
from typing import Callable

import requests

from src.editor.briefing import BriefingSegment, section_pause_after

logger = logging.getLogger(__name__)

URL = "https://generativelanguage.googleapis.com/v1beta/interactions"
STYLE = "Présentatrice ou présentateur de radio le matin, français, ton posé et clair."
MAX_BLOCK_CHARS = 3000  # about 3 minutes of speech, far below the model's limits
SEGMENT_PAUSE_S = 1.2
SECTION_PAUSE_S = 2.0
REQUEST_TIMEOUT_S = 300
MAX_ATTEMPTS = 4
RETRY_WAIT_S = 65  # the free tier counts requests per minute
SPOKEN_CHARS_PER_S = 15
MIN_SPOKEN_SHARE = 0.65  # audio shorter than this share of the expected length is cut off
MAX_SPOKEN_SHARE = 2.0  # longer than this, plus a margin, the model is babbling
MAX_MARGIN_S = 10


class GeminiUnavailable(RuntimeError):
    """The API cannot deliver the briefing."""


def text_blocks(segments: list[BriefingSegment]) -> list[tuple[str, float]]:
    """(text of one request, pause after it): whole segments, never across two sections."""
    blocks: list[tuple[str, float]] = []
    texts: list[str] = []
    for number, segment in enumerate(segments):
        texts.append(segment.text)
        section_ends = section_pause_after(segments, number)
        following = segments[number + 1].text if number + 1 < len(segments) else None
        full = following is not None and len("\n\n".join([*texts, following])) > MAX_BLOCK_CHARS
        if following is None or section_ends or full:
            blocks.append(("\n\n".join(texts), SECTION_PAUSE_S if section_ends else SEGMENT_PAUSE_S))
            texts = []
    return blocks


def request_speech(api_key: str, model: str, voice: str, text: str, timeout_s: float) -> list[bytes]:
    """The WAV files the model answers with."""
    response = requests.post(
        URL,
        headers={"x-goog-api-key": api_key},
        json={
            "model": model,
            "input": [{"type": "user_input", "content": [{
                "type": "text", "text": text,
                "annotations": [{"type": "speech_metadata", "style": STYLE}],
            }]}],
            "response_format": {"type": "audio"},
            "generation_config": {"speech_config": [{"voice": voice}]},
        },
        timeout=(min(10, timeout_s), timeout_s),
    )
    response.raise_for_status()
    answer = response.json()
    if answer.get("status") != "completed":
        raise ValueError("unfinished answer")
    return [
        base64.b64decode(part["data"])
        for step in answer["steps"] if step.get("type") == "model_output"
        for part in step.get("content", []) if part.get("type") == "audio"
    ]


def _retryable(error: Exception) -> bool:
    if isinstance(error, requests.HTTPError):
        status = error.response.status_code
        return status == 429 or status >= 500
    return not isinstance(error, requests.exceptions.InvalidHeader)  # a malformed key stays so


def _reason(error: Exception) -> str:
    """A request error may quote a header, so the key: only its kind is given."""
    if isinstance(error, requests.HTTPError):
        return f"HTTP {error.response.status_code}"
    if isinstance(error, requests.RequestException):
        return type(error).__name__
    return f"{type(error).__name__}: {error}"


class GeminiTTS:
    def __init__(
        self,
        api_key: str,
        voice: str,
        model: str,
        output_dir: str | Path,
        fetch: Callable[[str, str, str, str, float], list[bytes]] = request_speech,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.api_key = api_key
        self.voice = voice
        self.model = model
        self.output_dir = Path(output_dir)
        self.fetch = fetch
        self.clock = clock
        self.sleep = sleep

    def _speak(self, text: str, deadline: float) -> tuple[wave._wave_params, bytes]:
        for attempt in range(1, MAX_ATTEMPTS + 1):
            left = deadline - self.clock()
            if left <= 0:
                raise GeminiUnavailable("out of time")
            try:
                parts = self.fetch(self.api_key, self.model, self.voice, text, min(left, REQUEST_TIMEOUT_S))
                params, frames = None, b""
                for part in parts:
                    with wave.open(io.BytesIO(part)) as audio:
                        params = params or audio.getparams()
                        frames += audio.readframes(audio.getnframes())
                if params is None:
                    raise ValueError("no audio in the answer")
                seconds = len(frames) / (params.framerate * params.sampwidth * params.nchannels)
                expected = len(text) / SPOKEN_CHARS_PER_S
                if not expected * MIN_SPOKEN_SHARE <= seconds <= expected * MAX_SPOKEN_SHARE + MAX_MARGIN_S:
                    raise ValueError(f"{seconds:.0f}s of audio for {len(text)} characters")
                return params, frames
            except (requests.RequestException, ValueError, KeyError, TypeError, wave.Error, EOFError) as error:
                last = attempt == MAX_ATTEMPTS or not _retryable(error)
                if last or deadline - self.clock() <= RETRY_WAIT_S:
                    raise GeminiUnavailable(_reason(error)) from error
                logger.warning("Gemini attempt %d failed (%s), retrying", attempt, _reason(error))
                self.sleep(RETRY_WAIT_S)
        raise AssertionError("unreachable")

    def synthesize(self, segments: list[BriefingSegment], filename: str, budget_s: float) -> Path:
        blocks = text_blocks(segments)
        if not blocks:
            raise GeminiUnavailable("nothing to say")
        deadline = self.clock() + budget_s
        audio: list[tuple[bytes, float]] = []
        for number, (text, pause) in enumerate(blocks, 1):
            params, frames = self._speak(text, deadline)
            logger.info("Gemini: part %d/%d done", number, len(blocks))
            audio.append((frames, pause))
        self.output_dir.mkdir(parents=True, exist_ok=True)
        path = self.output_dir / f"{filename}.wav"
        with wave.open(str(path), "wb") as out:
            out.setparams(params)
            for number, (frames, pause) in enumerate(audio, 1):
                out.writeframes(frames)
                if number < len(audio):
                    out.writeframes(bytes(int(pause * params.framerate) * params.sampwidth * params.nchannels))
        return path
