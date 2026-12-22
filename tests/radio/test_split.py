from pathlib import Path

from src.radio.split import FADE_S, GAIN_FILTER, plan_cuts, plan_end, quiet_runs, split_at_pauses

LOUD, QUIET = 1.0, 0.05


def _levels(seconds: float, pauses: dict[float, float], frame_s: float = 0.05) -> list[float]:
    """Loud signal with quiet pauses {start_s: length_s}."""
    spans = [(round(s / frame_s), round((s + ln) / frame_s)) for s, ln in pauses.items()]
    return [
        QUIET if any(a <= k < b for a, b in spans) else LOUD
        for k in range(round(seconds / frame_s))
    ]


def test_quiet_runs_returns_start_and_end_frames():
    assert quiet_runs([1, 0, 0, 1, 0], threshold=0.5) == [(1, 3), (4, 5)]


def test_short_audio_is_not_cut():
    assert plan_cuts(_levels(200, {}), frame_s=0.05) == []


def test_cut_lands_in_the_longest_pause_of_the_window():
    levels = _levels(400, {160: 0.3, 200: 0.9, 225: 0.4})
    assert plan_cuts(levels, frame_s=0.05) == [200.45]


def test_pauses_too_early_or_too_late_are_ignored():
    # 100 s is below the 150 s minimum, 235 s above the 230 s Alexa cap.
    levels = _levels(400, {100: 2.0, 235: 2.0, 180: 0.2})
    assert plan_cuts(levels, frame_s=0.05) == [180.1]


def test_without_any_pause_cut_at_the_maximum():
    assert plan_cuts(_levels(300, {}), frame_s=0.05) == [230.0]


def test_every_chunk_fits_alexa_limit():
    levels = _levels(700, {170: 0.5, 390: 0.5, 600: 0.5})
    cuts = plan_cuts(levels, frame_s=0.05)
    bounds = [0.0, *cuts, 700.0]
    assert all(b - a <= 230 for a, b in zip(bounds, bounds[1:], strict=False))


def test_end_is_the_long_pause_where_the_journal_hands_over():
    # Journal ends at 620 s (1 s pause); the next programme follows.
    levels = _levels(700, {300: 1.5, 620: 1.0, 660: 0.3})
    assert plan_end(levels, frame_s=0.05) == 620.5


def test_end_keeps_everything_without_a_clear_pause():
    levels = _levels(700, {600: 0.4, 650: 0.5})
    assert plan_end(levels, frame_s=0.05) is None


def _fake_run(calls):
    def run(cmd, **kwargs):
        calls.append(cmd)
        Path(cmd[-1]).write_bytes(b"x")

        class R:
            returncode = 0
        return R()
    return run


def test_split_at_pauses_encodes_each_segment_for_alexa(tmp_path: Path):
    calls = []
    chunks = split_at_pauses(
        tmp_path / "j.mp3", run=_fake_run(calls), levels_of=lambda p: _levels(300, {200: 1.0}),
    )

    assert [c.name for c in chunks] == ["j.alexa-1.mp3", "j.alexa-2.mp3"]
    first, second = calls
    assert first[first.index("-ss") + 1] == "0.000" and first[first.index("-to") + 1] == "200.500"
    assert second[second.index("-ss") + 1] == "200.500"
    assert second[second.index("-to") + 1] == "300.000"
    assert "16000" in first and "48k" in first
    assert first[first.index("-af") + 1] == GAIN_FILTER
    # Seek on the input: chunk timestamps restart at 0, so the fade lands at
    # the end of the chunk and not at the same offset in the raw recording.
    assert first.index("-ss") < first.index("-i") and first.index("-to") < first.index("-i")


def test_by_default_last_chunk_keeps_the_whole_recording_with_a_fade(tmp_path: Path):
    # End trimming cut an interview answer on 2026-12-03 15h: off by default.
    calls = []
    split_at_pauses(
        tmp_path / "j.mp3", run=_fake_run(calls),
        levels_of=lambda p: _levels(700, {200: 1.0, 400: 1.0, 620: 1.0}),
    )

    last = calls[-1]
    assert last[last.index("-to") + 1] == "700.000"
    assert "afade" in last[last.index("-af") + 1]


def test_last_chunk_stops_at_the_journal_end_with_a_fade(tmp_path: Path):
    calls = []
    split_at_pauses(
        tmp_path / "j.mp3", run=_fake_run(calls),
        levels_of=lambda p: _levels(700, {200: 1.0, 400: 1.0, 620: 1.0}), trim_end=True,
    )

    last = calls[-1]
    start = float(last[last.index("-ss") + 1])
    assert last[last.index("-to") + 1] == "620.500"
    fade_start = 620.5 - start - FADE_S
    assert last[last.index("-af") + 1] == f"{GAIN_FILTER},afade=t=out:st={fade_start:.3f}:d={FADE_S}"


def test_custom_filters_replace_the_default_gain(tmp_path: Path):
    calls = []
    split_at_pauses(
        tmp_path / "j.mp3", run=_fake_run(calls), levels_of=lambda p: _levels(100, {}),
        filters="loudnorm=I=-16",
    )
    assert calls[0][calls[0].index("-af") + 1].startswith("loudnorm=I=-16,afade")
