from __future__ import annotations

import logging
import time
from pathlib import Path

import boto3

logger = logging.getLogger(__name__)

MAX_SSML_CHARS = 3000
MAX_RETRIES = 2


def chunk_ssml(ssml: str, max_chars: int = MAX_SSML_CHARS) -> list[str]:
    """Split SSML into chunks that fit within Polly's character limit.

    Strips <speak> and <prosody> wrappers, splits plain text on sentence
    boundaries, then re-wraps each chunk with both tags.
    """
    import re

    inner = ssml
    if inner.startswith("<speak>"):
        inner = inner[7:]
    if inner.endswith("</speak>"):
        inner = inner[:-8]

    # Extract and strip nested wrappers (amazon:auto-breaths, prosody, etc.)
    wrapper_tags_open = ""
    wrapper_tags_close = ""
    # Iteratively peel off opening/closing wrapper tags
    while True:
        m = re.match(r'(<(?:prosody|amazon:\S+)[^>]*>)(.*)(</(?:prosody|amazon:\S+)>)$', inner, re.DOTALL)
        if not m:
            break
        wrapper_tags_open += m.group(1)
        wrapper_tags_close = m.group(3) + wrapper_tags_close
        inner = m.group(2)

    wrapper_open = f"<speak>{wrapper_tags_open}"
    wrapper_close = f"{wrapper_tags_close}</speak>"
    overhead = len(wrapper_open) + len(wrapper_close)
    max_inner = max_chars - overhead

    if len(inner) <= max_inner:
        return [f"{wrapper_open}{inner}{wrapper_close}"]

    chunks: list[str] = []
    remaining = inner

    while remaining:
        if len(remaining) <= max_inner:
            chunks.append(f"{wrapper_open}{remaining}{wrapper_close}")
            break

        # Best: split right after a <break .../> tag within the limit
        search_region = remaining[:max_inner]
        split_at = -1
        for m in re.finditer(r'<break[^/]*/>', search_region):
            split_at = m.end()

        # Fallback: split after ". " sentence boundary
        if split_at == -1:
            split_at = search_region.rfind(". ")
            if split_at != -1:
                split_at += 2

        # Fallback: split at space
        if split_at == -1:
            split_at = search_region.rfind(" ")
            if split_at != -1:
                split_at += 1

        # Last resort: hard split at limit
        if split_at <= 0:
            split_at = max_inner

        # Safety: never split inside an XML tag — back up before the '<'
        tag_open = remaining[:split_at].rfind("<")
        tag_close = remaining[:split_at].rfind(">")
        if tag_open > tag_close:
            # We're inside an unclosed tag; back up to before it
            split_at = tag_open

        chunk_text = remaining[:split_at]
        remaining = remaining[split_at:]
        chunks.append(f"{wrapper_open}{chunk_text}{wrapper_close}")

    return chunks


class PollyTTS:
    """Amazon Polly Neural TTS implementation."""

    def __init__(self, voice: str = "Lea", output_dir: str = "output/") -> None:
        self.voice = voice
        self.output_dir = Path(output_dir)
        self.output_dir.mkdir(parents=True, exist_ok=True)

    def synthesize(self, ssml: str, filename: str) -> Path:
        """Convert SSML to MP3 via Amazon Polly. Handles chunking."""
        client = boto3.client("polly")
        chunks = chunk_ssml(ssml)

        logger.info("Synthesizing %d SSML chunk(s) with voice %s", len(chunks), self.voice)

        parts: list[bytes] = []

        for i, chunk in enumerate(chunks):
            parts.append(self._synthesize_chunk(client, chunk))
            logger.info("Chunk %d/%d synthesized", i + 1, len(chunks))

        if not parts:
            raise RuntimeError("No audio was synthesized — SSML may be empty")
        # MP3 is a stream of independent frames: the parts can simply be joined.
        output_path = self.output_dir / f"{filename}.mp3"
        output_path.write_bytes(b"".join(parts))
        logger.info("Audio saved to %s", output_path)
        return output_path

    def _synthesize_chunk(self, client: object, ssml: str) -> bytes:
        """Synthesize a single SSML chunk with retry + exponential backoff."""
        for i in range(MAX_RETRIES):
            try:
                response = client.synthesize_speech(
                    Text=ssml,
                    TextType="ssml",
                    OutputFormat="mp3",
                    VoiceId=self.voice,
                    Engine="neural",
                )
                return response["AudioStream"].read()
            except Exception as e:
                logger.warning("Polly synthesis error (attempt %d): %s", i + 1, e)
                logger.debug("Failing SSML chunk (%.500s...)", ssml)
                if i < MAX_RETRIES - 1:
                    time.sleep(2 ** i)
                else:
                    raise
        raise RuntimeError("Polly synthesis failed")
