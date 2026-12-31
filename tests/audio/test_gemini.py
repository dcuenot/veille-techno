import base64
import io
import wave
from unittest.mock import MagicMock, patch

import pytest
import requests

from src.audio.gemini import (
    MAX_ATTEMPTS,
    RETRY_WAIT_S,
    SECTION_PAUSE_S,
    SEGMENT_PAUSE_S,
    GeminiTTS,
    GeminiUnavailable,
    request_speech,
    text_blocks,
)
from src.editor.briefing import BriefingSegment

RATE = 24000


def wav(seconds: float) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(RATE)
        out.writeframes(b"\x01\x00" * int(seconds * RATE))
    return buffer.getvalue()


def http_error(status: int) -> requests.HTTPError:
    return requests.HTTPError("secret body", response=MagicMock(status_code=status))


def news(text: str, section: str = "general") -> BriefingSegment:
    return BriefingSegment(type="news", text=text, section=section)


def tts(tmp_path, fetch, **kwargs) -> GeminiTTS:
    return GeminiTTS("key", "Kore", "model", tmp_path, fetch=fetch, sleep=MagicMock(), **kwargs)


def test_segments_are_grouped_up_to_the_limit_and_split_between_sections():
    long = "a" * 2000
    segments = [news(long), news(long), news("court."), news("tech.", "tech")]

    blocks = text_blocks(segments)

    assert blocks == [
        (long, SEGMENT_PAUSE_S),
        (f"{long}\n\ncourt.", SECTION_PAUSE_S),
        ("tech.", SEGMENT_PAUSE_S),
    ]


def test_the_parts_are_joined_with_their_pause(tmp_path):
    fetch = MagicMock(side_effect=[[wav(1)], [wav(1)]])

    path = tts(tmp_path, fetch).synthesize([news("Un."), news("Deux.", "tech")], "b", 600)

    with wave.open(str(path)) as audio:
        assert audio.getnframes() == int((2 + SECTION_PAUSE_S) * RATE)
        assert audio.getframerate() == RATE
    assert [call.args[3] for call in fetch.call_args_list] == ["Un.", "Deux."]


@pytest.mark.parametrize("failure", [http_error(429), http_error(503), requests.Timeout(), []])
def test_a_passing_failure_is_tried_again(tmp_path, failure):
    fetch = MagicMock(side_effect=[failure, [wav(1)]])
    engine = tts(tmp_path, fetch)

    engine.synthesize([news("Un.")], "b", 600)

    engine.sleep.assert_called_once_with(RETRY_WAIT_S)


def test_cut_off_audio_is_refused(tmp_path):
    fetch = MagicMock(return_value=[wav(1)])

    with pytest.raises(GeminiUnavailable, match="1s of audio"):
        tts(tmp_path, fetch).synthesize([news("a" * 300)], "b", 600)

    assert fetch.call_count == MAX_ATTEMPTS


def test_a_refused_request_is_not_retried_and_its_body_is_not_quoted(tmp_path):
    fetch = MagicMock(side_effect=http_error(403))

    with pytest.raises(GeminiUnavailable) as error:
        tts(tmp_path, fetch).synthesize([news("Un.")], "b", 600)

    assert str(error.value) == "HTTP 403"
    assert fetch.call_count == 1


def test_no_wait_is_started_that_the_budget_cannot_hold(tmp_path):
    engine = tts(tmp_path, MagicMock(side_effect=http_error(429)), clock=lambda: 0.0)

    with pytest.raises(GeminiUnavailable):
        engine.synthesize([news("Un.")], "b", RETRY_WAIT_S)

    engine.sleep.assert_not_called()


def test_the_key_goes_in_a_header_and_every_audio_part_is_decoded():
    answer = {"status": "completed", "steps": [
        {"type": "thought"},
        {"type": "model_output", "content": [{"type": "audio", "data": base64.b64encode(b"one").decode()}]},
    ]}
    with patch("src.audio.gemini.requests.post") as post:
        post.return_value.json.return_value = answer
        assert request_speech("key", "model", "Kore", "Bonjour.", 60) == [b"one"]

    url, sent = post.call_args.args[0], post.call_args.kwargs
    assert "key" not in url and sent["headers"] == {"x-goog-api-key": "key"}
    assert sent["json"]["generation_config"] == {"speech_config": [{"voice": "Kore"}]}


def test_a_key_quoted_by_a_request_error_is_neither_retried_nor_repeated(tmp_path, caplog):
    fetch = MagicMock(side_effect=requests.exceptions.InvalidHeader("in header value: 'SECRET'"))

    with pytest.raises(GeminiUnavailable) as error:
        tts(tmp_path, fetch).synthesize([news("Un.")], "b", 600)

    assert str(error.value) == "InvalidHeader" and fetch.call_count == 1
    assert "SECRET" not in caplog.text


def test_runaway_audio_is_refused(tmp_path):
    with pytest.raises(GeminiUnavailable):
        tts(tmp_path, MagicMock(return_value=[wav(30)])).synthesize([news("Un.")], "b", 600)


def test_an_unfinished_answer_is_refused():
    with patch("src.audio.gemini.requests.post") as post:
        post.return_value.json.return_value = {"status": "incomplete", "steps": []}
        with pytest.raises(ValueError, match="unfinished"):
            request_speech("key", "model", "Kore", "Bonjour.", 60)
