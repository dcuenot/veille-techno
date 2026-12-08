from __future__ import annotations

import io
import wave
from pathlib import Path

import pytest

from src.audio import voxtral
from src.editor.briefing import BriefingSegment

SEGMENTS = [
    BriefingSegment("intro", "Bonjour. Voici le brief."),
    BriefingSegment("news", "Premier sujet."),
    BriefingSegment("news", "Second sujet."),
    BriefingSegment("outro", "Bonne journee."),
]


def _wav(seconds: float, rate: int = 24000) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(rate)
        out.writeframes(b"\x01\x00" * int(seconds * rate))
    return buffer.getvalue()


class _Clock:
    def __init__(self, step: float) -> None:
        self.now, self.step = 0.0, step

    def __call__(self) -> float:
        self.now += self.step
        return self.now


def test_segments_are_spoken_sentence_by_sentence_with_pauses():
    plan = voxtral.speech_plan(SEGMENTS)
    assert [text for text, _ in plan] == [
        "Bonjour.", "Voici le brief.", "Premier sujet.", "Second sujet.", "Bonne journee."]
    pauses = [pause for _, pause in plan]
    assert pauses[0] == voxtral.SENTENCE_PAUSE_S
    assert pauses[1] == voxtral.SEGMENT_PAUSE_S
    assert pauses[3] == voxtral.SEGMENT_PAUSE_S


def test_audio_is_assembled_with_the_pauses(tmp_path: Path):
    engine = voxtral.VoxtralTTS("http://vps", "fr_female", tmp_path, fetch=lambda *_: _wav(1.0))
    path = engine.synthesize(SEGMENTS, "briefing-test", budget_s=3600)
    with wave.open(str(path)) as audio:
        seconds = audio.getnframes() / audio.getframerate()
    expected = 5 + sum(pause for _, pause in voxtral.speech_plan(SEGMENTS))
    assert seconds == pytest.approx(expected, abs=0.01)


def test_gives_up_at_once_when_the_budget_cannot_hold_the_briefing(tmp_path: Path):
    calls: list[str] = []
    engine = voxtral.VoxtralTTS("http://vps", "fr_female", tmp_path,
                                fetch=lambda url, voice, text: calls.append(text))
    with pytest.raises(voxtral.VoxtralUnavailable):
        engine.synthesize(SEGMENTS, "briefing-test", budget_s=1)
    assert calls == []


def test_gives_up_when_the_deadline_passes_midway(tmp_path: Path):
    engine = voxtral.VoxtralTTS("http://vps", "fr_female", tmp_path,
                                fetch=lambda *_: _wav(0.1), clock=_Clock(step=100))
    with pytest.raises(voxtral.VoxtralUnavailable):
        engine.synthesize(SEGMENTS, "briefing-test", budget_s=150)


def test_server_errors_are_reported_as_unavailable(tmp_path: Path):
    def broken(*_):
        raise OSError("no route")

    engine = voxtral.VoxtralTTS("http://vps", "fr_female", tmp_path, fetch=broken)
    with pytest.raises(voxtral.VoxtralUnavailable):
        engine.synthesize(SEGMENTS, "briefing-test", budget_s=3600)
