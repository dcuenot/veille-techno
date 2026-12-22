from pathlib import Path
from unittest.mock import MagicMock, patch

from src.audio.polly import PollyTTS, chunk_ssml


def test_chunk_ssml_short_text():
    ssml = "<speak>Short text.</speak>"
    chunks = chunk_ssml(ssml, max_chars=3000)
    assert len(chunks) == 1
    assert chunks[0] == "<speak>Short text.</speak>"


def test_chunk_ssml_long_text():
    sentence = "Ceci est une phrase de test. "
    body = sentence * 150  # ~4200 chars
    ssml = f"<speak>{body}</speak>"
    chunks = chunk_ssml(ssml, max_chars=3000)
    assert len(chunks) >= 2
    for chunk in chunks:
        assert chunk.startswith("<speak>")
        assert chunk.endswith("</speak>")
        assert len(chunk) <= 3000


def test_chunk_ssml_preserves_all_text():
    sentence = "Phrase numero {}. "
    body = "".join(sentence.format(i) for i in range(100))
    ssml = f"<speak>{body}</speak>"
    chunks = chunk_ssml(ssml, max_chars=3000)
    recombined = "".join(
        c.replace("<speak>", "").replace("</speak>", "")
        for c in chunks
    )
    assert recombined == body


def test_chunk_ssml_splits_on_break_tags():
    """Prefer splitting at <break/> boundaries, never inside a tag."""
    inner = (
        'Phrase un.<break strength="strong"/> '
        'Phrase deux.<break strength="strong"/> '
        'Phrase trois.<break strength="x-strong"/> '
        'Phrase quatre.'
    )
    ssml = f"<speak>{inner}</speak>"
    # Force a small limit so it must split
    chunks = chunk_ssml(ssml, max_chars=80)
    assert len(chunks) >= 2
    for chunk in chunks:
        assert chunk.startswith("<speak>")
        assert chunk.endswith("</speak>")
        # No chunk should contain a broken/truncated XML tag
        import re
        # Every < should have a matching >
        tags = re.findall(r'<[^>]*$', chunk.replace("<speak>", "").replace("</speak>", ""))
        assert tags == [], f"Broken tag found in chunk: {chunk}"


def test_chunk_ssml_preserves_prosody_with_breaks():
    """Chunking with prosody wrapper and break tags should produce valid SSML."""
    inner = (
        'Bonjour.<break strength="strong"/> '
        'Les nouvelles du jour.<break strength="x-strong"/> '
        'A demain.'
    )
    ssml = f'<speak><prosody rate="95%" volume="x-loud">{inner}</prosody></speak>'
    chunks = chunk_ssml(ssml, max_chars=120)
    assert len(chunks) >= 2
    for chunk in chunks:
        assert '<prosody rate="95%" volume="x-loud">' in chunk
        assert "</prosody></speak>" in chunk


@patch("src.audio.polly.chunk_ssml", return_value=["a", "b"])
@patch("src.audio.polly.boto3.client")
def test_polly_writes_the_parts_in_order(mock_boto_client: MagicMock, _chunk, tmp_path: Path):
    mock_polly = mock_boto_client.return_value
    mock_polly.synthesize_speech.side_effect = [
        {"AudioStream": MagicMock(read=MagicMock(return_value=part))} for part in (b"one-", b"two")
    ]

    result = PollyTTS(voice="Lea", output_dir=str(tmp_path)).synthesize("<speak/>", "test-briefing")

    assert result == tmp_path / "test-briefing.mp3"
    assert result.read_bytes() == b"one-two"


@patch("src.audio.polly.time.sleep")
@patch("src.audio.polly.boto3.client")
def test_polly_retries_on_failure(mock_boto_client: MagicMock, _sleep, tmp_path: Path):
    mock_polly = mock_boto_client.return_value
    mock_polly.synthesize_speech.side_effect = [
        Exception("Transient error"),
        {"AudioStream": MagicMock(read=MagicMock(return_value=b"audio"))},
    ]

    PollyTTS(voice="Lea", output_dir=str(tmp_path)).synthesize("<speak>Test.</speak>", "retry-test")

    assert mock_polly.synthesize_speech.call_count == 2
