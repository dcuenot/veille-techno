from __future__ import annotations

import io
import wave
from pathlib import Path
from unittest.mock import MagicMock

import pytest
import requests

from src.audio import voxtral
from src.editor.briefing import BriefingSegment

SEGMENTS = [
    BriefingSegment("intro", "Bonjour. Voici le brief."),
    BriefingSegment("news", "Premier sujet."),
    BriefingSegment("news", "Second sujet."),
    BriefingSegment("outro", "Bonne journee."),
]


def _wav(seconds: float, rate: int = 24000, amplitude: int = 1) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(rate)
        out.writeframes(amplitude.to_bytes(2, "little") * int(seconds * rate))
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
        "Bonjour. Voici le brief.", "Premier sujet.", "Second sujet.", "Bonne journee."]
    short, long = voxtral.SEGMENT_PAUSE_S, voxtral.SECTION_PAUSE_S
    assert [pause for _, pause in plan] == [short, short, long, short]  # long before the outro


def test_long_sentences_stay_separate_with_a_short_pause_between():
    plan = voxtral.speech_plan([BriefingSegment("a", "Une premiere phrase assez longue pour rester seule. "
                             "Une seconde phrase tout aussi longue que la premiere.")])
    assert [pause for _, pause in plan] == [voxtral.SENTENCE_PAUSE_S, voxtral.SEGMENT_PAUSE_S]


def test_audio_is_assembled_with_the_pauses(tmp_path: Path):
    engine = voxtral.VoxtralTTS("http://vps", "fr_female", tmp_path, fetch=lambda *_: _wav(1.0))
    path = engine.synthesize(SEGMENTS, "briefing-test", budget_s=3600)
    with wave.open(str(path)) as audio:
        seconds = audio.getnframes() / audio.getframerate()
    expected = 4 + sum(pause for _, pause in voxtral.speech_plan(SEGMENTS))
    assert seconds == pytest.approx(expected, abs=0.01)


def test_gives_up_at_once_when_the_budget_cannot_hold_the_briefing(tmp_path: Path):
    calls: list[str] = []
    engine = voxtral.VoxtralTTS("http://vps", "fr_female", tmp_path,
                                fetch=lambda url, voice, text, timeout_s: calls.append(text))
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


def _tone(seconds: float, lead: float = 0.0, tail: float = 0.0, rate: int = 24000) -> bytes:
    """Loud speech surrounded by faint noise (mouth sounds) on both sides."""
    import array
    faint = array.array("h", [300] * int(lead * rate))
    loud = array.array("h", [10000] * int(seconds * rate))
    after = array.array("h", [300] * int(tail * rate))
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(rate)
        out.writeframes((faint + loud + after).tobytes())
    return buffer.getvalue()


def _seconds(path: Path) -> float:
    with wave.open(str(path)) as audio:
        return audio.getnframes() / audio.getframerate()


def test_short_sentences_are_spoken_together_with_the_next_one():
    plan = voxtral.speech_plan([
        BriefingSegment("a", "Son programme ? Expulsion d'étrangers, patrouille citoyenne "
                             "et fin du financement public."),
        BriefingSegment("b", "Une phrase assez longue pour tenir debout toute seule dans le brief. Ok."),
    ])
    assert [text for text, _ in plan] == [
        "Son programme ? Expulsion d'étrangers, patrouille citoyenne et fin du financement public.",
        "Une phrase assez longue pour tenir debout toute seule dans le brief. Ok.",
    ]


def test_faint_noise_around_the_speech_is_trimmed(tmp_path: Path):
    def noisy(*_):
        return _tone(2.0, lead=0.5, tail=0.5)

    engine = voxtral.VoxtralTTS("http://vps", "fr_female", tmp_path, fetch=noisy)
    path = engine.synthesize([BriefingSegment("a", "Une phrase de taille normale pour le test.")], "t", 3600)
    # 2 s of speech + 2 x 0.1 s margin + the pause after the sentence
    assert _seconds(path) == pytest.approx(2.2 + voxtral.SEGMENT_PAUSE_S, abs=0.05)


def test_a_clip_far_too_long_for_its_text_is_retried(tmp_path: Path):
    answers = iter([_wav(9.0), _wav(2.0)])
    engine = voxtral.VoxtralTTS("http://vps", "fr_female", tmp_path, fetch=lambda *_: next(answers))
    path = engine.synthesize([BriefingSegment("a", "Une phrase de taille normale pour le test.")], "t", 3600)
    assert _seconds(path) < 4


def test_a_clip_still_too_long_after_retries_is_cut_to_its_expected_length(tmp_path: Path):
    engine = voxtral.VoxtralTTS("http://vps", "fr_female", tmp_path, fetch=lambda *_: _wav(30.0))
    text = "Une phrase de taille normale pour le test."
    path = engine.synthesize([BriefingSegment("a", text)], "t", 3600)
    assert _seconds(path) == pytest.approx(voxtral.max_clip_seconds(text) + voxtral.SEGMENT_PAUSE_S, abs=0.05)


TEXT = "Une phrase de taille normale pour le test."


def _tokens(heard: str, step: float = 0.2):
    """Whisper-like tokens: one per word, `step` seconds each."""
    return [(" " + w, i * step, (i + 1) * step) for i, w in enumerate(heard.split())]


def test_a_faithful_clip_needs_no_cut():
    match = voxtral.match_speech(TEXT, _tokens(TEXT))
    assert match.ok and match.start is None and match.end is None


def test_babble_before_the_sentence_is_located():
    match = voxtral.match_speech(TEXT, _tokens("dissonne les filles. " + TEXT))
    assert match.ok and match.start == pytest.approx(0.6) and match.end is None


def test_a_stray_word_after_the_sentence_is_located():
    match = voxtral.match_speech(TEXT, _tokens(TEXT + " Ouf !"))
    assert match.ok and match.end == pytest.approx(1.6)


def test_swallowed_first_words_are_rejected():
    assert not voxtral.match_speech(TEXT, _tokens("normale pour le test.")).ok


@pytest.mark.parametrize(
    ("text", "heard"),
    [
        ("Côté tech, une faille touche des millions de serveurs.", "tech, une faille touche des millions de serveurs."),
        ("Restons sur la diplomatie avec un sommet à Genève.", "sur la diplomatie avec un sommet à Genève."),
        ("L'intrusion a été vue par les équipes internes.", "La fusion a été vue par les équipes internes."),
    ],
)
def test_a_swallowed_or_garbled_opening_is_rejected(text: str, heard: str):
    match = voxtral.match_speech(text, _tokens(heard))
    assert not match.opening


def test_a_name_spelled_differently_at_the_opening_is_accepted():
    text = "Zelensky doit rencontrer les dirigeants européens ce soir."
    assert voxtral.match_speech(text, _tokens("Selenski doit rencontrer les dirigeants européens ce soir.")).ok


@pytest.mark.parametrize(
    ("text", "heard"),
    [
        ("Cependant, les marchés restent calmes ce matin.", "pendant, les marchés restent calmes ce matin."),
        ("Aujourd'hui, les marchés restent calmes partout.", "jourd'hui, les marchés restent calmes partout."),
    ],
)
def test_a_long_first_word_that_lost_a_syllable_is_rejected(text: str, heard: str):
    assert not voxtral.match_speech(text, _tokens(heard)).opening


@pytest.mark.parametrize(
    ("text", "heard"),
    [
        ("Deux chercheurs ont découvert une faille.", "2 chercheurs ont découvert une faille."),
        ("En 2026, l'Europe change ses règles.", "En deux mille vingt-six, l'Europe change ses règles."),
    ],
)
def test_figures_written_another_way_do_not_reject_the_opening(text: str, heard: str):
    assert voxtral.match_speech(text, _tokens(heard)).opening


@pytest.mark.parametrize(
    ("heard", "kept"),
    [
        # the second clip has its opening and the right content: it wins although longer
        (["tech, une faille touche des millions de serveurs.",
          "Côté tech, une faille touche des millions de serveurs."], 3.0),
        # right content without the opening beats wrong content with it, after two tries
        (["tech, une faille touche des millions de serveurs.", "Côté tech, tout autre chose.",
          "tout autre chose ici."], 2.0),
    ],
)
def test_the_opening_decides_only_between_clips_with_the_right_content(tmp_path: Path, heard: list, kept: float):
    text = "Côté tech, une faille touche des millions de serveurs."
    answers = iter([_tokens(h) for h in heard])
    clips = iter([_wav(2.0), _wav(3.0), _wav(2.5)])
    engine = voxtral.VoxtralTTS(
        "http://vps", "fr_female", tmp_path, fetch=lambda *_: next(clips), transcribe=lambda wav: next(answers),
    )
    path = engine.synthesize([BriefingSegment("a", text)], "t", 3600)
    assert _seconds(path) == pytest.approx(kept + voxtral.SEGMENT_PAUSE_S, abs=0.05)


def test_an_opening_the_checker_never_hears_costs_one_more_attempt(tmp_path: Path):
    calls: list[str] = []

    def fetch(*_):
        calls.append("x")
        return _wav(2.5)

    engine = voxtral.VoxtralTTS(
        "http://vps", "fr_female", tmp_path, fetch=fetch,
        transcribe=lambda wav: _tokens("Entropique publie un nouveau modèle ce matin."),
    )
    engine.synthesize([BriefingSegment("a", "Anthropic publie un nouveau modèle ce matin.")], "t", 3600)
    assert len(calls) == voxtral.MAX_OPENING_ATTEMPTS


def test_unrelated_speech_is_rejected():
    assert not voxtral.match_speech(TEXT, _tokens("tout autre chose ici")).ok


def test_spelling_of_names_spaces_and_numbers_does_not_matter():
    text = "TeamViewer et Ulrich Zygmunt sont notés 10 sur 10 depuis le 49.3."
    heard = "Team Viewer et Ulrich Sigmund sont notés 10 sur 10 depuis le 49,3."
    match = voxtral.match_speech(text, _tokens(heard))
    assert match.ok and match.start is None and match.end is None


def test_the_babble_is_cut_off_the_clip_without_asking_again(tmp_path: Path):
    calls: list[str] = []

    def fetch(*_):
        calls.append("x")
        return _wav(3.0)

    engine = voxtral.VoxtralTTS(
        "http://vps", "fr_female", tmp_path, fetch=fetch,
        transcribe=lambda wav: _tokens("dissonne les filles. " + TEXT, step=0.25),
    )
    path = engine.synthesize([BriefingSegment("a", TEXT)], "t", 3600)
    assert len(calls) == 1
    assert _seconds(path) == pytest.approx(3.0 - 0.75 + voxtral.SEGMENT_PAUSE_S, abs=0.35)


def test_the_clip_that_reads_as_its_text_wins(tmp_path: Path):
    heard = iter([_tokens("tout autre chose ici"), _tokens(TEXT)])
    clips = iter([_wav(2.0), _wav(2.5)])
    engine = voxtral.VoxtralTTS(
        "http://vps", "fr_female", tmp_path, fetch=lambda *_: next(clips), transcribe=lambda wav: next(heard),
    )
    path = engine.synthesize([BriefingSegment("a", TEXT)], "t", 3600)
    assert _seconds(path) == pytest.approx(2.5 + voxtral.SEGMENT_PAUSE_S, abs=0.05)


def test_an_unreachable_checker_does_not_stop_the_briefing(tmp_path: Path):
    def broken(wav):
        raise OSError("no route")

    engine = voxtral.VoxtralTTS("http://vps", "fr_female", tmp_path, fetch=lambda *_: _wav(2.0), transcribe=broken)
    path = engine.synthesize([BriefingSegment("a", TEXT)], "t", 3600)
    assert _seconds(path) > 2


def test_checker_url_follows_the_voice_server_host():
    assert voxtral.check_url("http://100.64.0.1:8808") == "http://100.64.0.1:8809"


def test_each_request_is_bounded_by_the_time_left(tmp_path: Path):
    timeouts = []

    def fetch(url, voice, text, timeout_s):
        timeouts.append(timeout_s)
        return _wav(2.0)

    engine = voxtral.VoxtralTTS("http://vps", "fr_female", tmp_path, fetch=fetch, clock=lambda: 0.0)
    engine.synthesize([BriefingSegment("a", TEXT)], "t", 120)

    assert timeouts == [120]


def test_a_silent_clip_is_retried_and_never_kept(tmp_path: Path):
    answers = iter([_wav(2.0, amplitude=0), _wav(2.0)])
    engine = voxtral.VoxtralTTS("http://vps", "fr_female", tmp_path, fetch=lambda *_: next(answers))

    with wave.open(str(engine.synthesize([BriefingSegment("a", TEXT)], "t", 3600))) as audio:
        assert any(audio.readframes(audio.getnframes()))
    assert next(answers, None) is None


def test_only_silence_falls_back(tmp_path: Path):
    engine = voxtral.VoxtralTTS("http://vps", "fr_female", tmp_path, fetch=lambda *_: _wav(2.0, amplitude=0))

    with pytest.raises(voxtral.VoxtralUnavailable):
        engine.synthesize([BriefingSegment("a", TEXT)], "t", 3600)


def test_an_unexpected_checker_answer_does_not_stop_the_briefing(tmp_path: Path):
    def broken(wav):
        raise TypeError("segments is not a list")

    engine = voxtral.VoxtralTTS("http://vps", "fr_female", tmp_path, fetch=lambda *_: _wav(2.0), transcribe=broken)

    assert engine.synthesize([BriefingSegment("a", TEXT)], "t", 3600).exists()


def test_the_section_pause_precedes_the_tech_news():
    plan = voxtral.speech_plan([
        BriefingSegment("news", "Une premiere nouvelle generale assez longue.", section="general"),
        BriefingSegment("news", "Une premiere nouvelle technique assez longue.", section="tech"),
    ])

    assert [pause for _, pause in plan] == [voxtral.SECTION_PAUSE_S, voxtral.SEGMENT_PAUSE_S]


@pytest.mark.parametrize("second", ["deadline", "timeout"])
def test_an_imperfect_clip_is_kept_when_no_retry_is_possible(tmp_path: Path, second):
    now = [0.0]
    calls = []

    def fetch(*_):
        calls.append(1)
        if len(calls) > 1:
            raise requests.ReadTimeout()
        now[0] = 100.0 if second == "deadline" else 1.0
        return _wav(30.0)  # far too long for the text

    engine = voxtral.VoxtralTTS("http://vps", "fr_female", tmp_path, fetch=fetch, clock=lambda: now[0])

    assert engine.synthesize([BriefingSegment("a", TEXT)], "t", 90).exists()


def test_a_tiny_clip_never_beats_a_full_one(tmp_path: Path):
    answers = iter([_wav(3.0), _wav(0.01), _wav(3.0)])
    engine = voxtral.VoxtralTTS(
        "http://vps", "fr_female", tmp_path, fetch=lambda *_: next(answers),
        transcribe=lambda wav: _tokens("rien a voir du tout", step=0.25),
    )

    with wave.open(str(engine.synthesize([BriefingSegment("a", TEXT)], "t", 3600))) as audio:
        assert audio.getnframes() / audio.getframerate() > 2


def test_the_speech_request_carries_the_timeout(monkeypatch):
    post = MagicMock()
    monkeypatch.setattr(voxtral.requests, "post", post)

    voxtral.fetch_speech("http://vps", "v", "t", 7)

    assert post.call_args.kwargs["timeout"] == (7, 7)


def _speech(*parts: tuple[float, int], rate: int = 24000) -> bytes:
    """WAV made of (seconds, amplitude) stretches."""
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(rate)
        for seconds, amplitude in parts:
            out.writeframes(amplitude.to_bytes(2, "little") * int(seconds * rate))
    return buffer.getvalue()


@pytest.mark.parametrize(
    ("text", "before_the_pause", "kept"),
    [
        # the sentence is complete before the pause: what follows is not in it
        ("Dans l'essentiel aujourd'hui, la tempête Eric.", "Dans l'essentiel aujourd'hui, la tempête Eric.", 2.0),
        # the words after the comma are still to come: they stay
        ("Dans l'essentiel aujourd'hui, la tempête Eric.", "Dans l'essentiel aujourd'hui,", 3.5),
        ("Il a répondu à la question sans hésiter, non.", "Il a répondu à la question sans hésiter,", 3.5),
        ("Elle a dit que la réponse était oui, oui.", "Elle a dit que la réponse était oui,", 3.5),
    ],
)
def test_sound_after_a_pause_is_cut_only_when_the_sentence_is_complete(
    tmp_path: Path, text: str, before_the_pause: str, kept: float,
):
    clip = _speech((2.0, 1000), (0.5, 0), (1.0, 1000))

    def transcribe(wav: bytes):
        return _tokens(before_the_pause if _wav_seconds(wav) < 3 else text)

    engine = voxtral.VoxtralTTS("http://vps", "fr_female", tmp_path, fetch=lambda *_: clip, transcribe=transcribe)
    path = engine.synthesize([BriefingSegment("a", text)], "t", 3600)

    assert _seconds(path) == pytest.approx(kept + voxtral.SEGMENT_PAUSE_S, abs=0.15)


def test_a_noise_with_a_pause_of_its_own_is_cut_whole(tmp_path: Path):
    text = "C'est la fin de ce dernier briefing de l'année."
    clip = _speech((2.0, 1000), (0.5, 0), (0.6, 1000), (0.4, 0), (0.6, 1000))

    def transcribe(wav: bytes):
        # with the first burst still in it, the head does not end like the sentence
        return _tokens(text + " D'accord." if 2.5 < _wav_seconds(wav) < 3.5 else text)

    engine = voxtral.VoxtralTTS("http://vps", "fr_female", tmp_path, fetch=lambda *_: clip, transcribe=transcribe)
    path = engine.synthesize([BriefingSegment("a", text)], "t", 3600)

    assert _seconds(path) == pytest.approx(2.0 + voxtral.SEGMENT_PAUSE_S, abs=0.15)


@pytest.mark.parametrize(
    ("heard", "complete"),
    [
        ("Il a répondu sans hésiter, non.", True),
        ("Il a répondu sans hésiter,", False),  # too short
        ("Il a répondu sans hésiter, oui oui.", False),  # ends otherwise
    ],
)
def test_a_sentence_is_complete_only_with_its_length_and_its_ending(heard: str, complete: bool):
    assert voxtral.says_it_all("Il a répondu sans hésiter, non.", heard) is complete


def test_a_long_stretch_after_a_pause_is_not_even_checked(tmp_path: Path):
    calls: list[float] = []

    def transcribe(wav: bytes):
        calls.append(_wav_seconds(wav))
        return _tokens("Une phrase de taille normale pour le test.")

    clip = _speech((1.0, 1000), (0.5, 0), (3.0, 1000))
    engine = voxtral.VoxtralTTS("http://vps", "fr_female", tmp_path, fetch=lambda *_: clip, transcribe=transcribe)
    engine.synthesize([BriefingSegment("a", "Une phrase de taille normale pour le test.")], "t", 3600)

    assert len(calls) == 1


def _wav_seconds(data: bytes) -> float:
    with wave.open(io.BytesIO(data)) as clip:
        return clip.getnframes() / clip.getframerate()
