"""Record franceinfo journals from the live stream and play the latest one.

record_journal: ffmpeg grabs the live stream for one slot, the file is
cut into Alexa chunks at speech pauses (48 kbps, 16 kHz, <= 230 s), uploaded to S3 and a
manifest is written. play_journal: plays the most recent manifest of the day
on the Echo via <audio> tags, then fires DONE_EVENT so Home Assistant can
chain the music.
"""
from __future__ import annotations

import json
import logging
import subprocess
import time
from pathlib import Path
from typing import Callable

from src.publisher.s3 import PUBLIC_PREFIX, cleanup_s3, upload_to_s3
from src.radio.slots import Slot, pick_latest
from src.radio.split import split_at_pauses

logger = logging.getLogger(__name__)

STREAM_URL = "https://icecast.radiofrance.fr/franceinfo-midfi.mp3"
S3_PREFIX = f"{PUBLIC_PREFIX}radio/"
S3_KEEP = 30
DONE_EVENT = "radio_journal_done"
JOURNAL_SOURCE = "franceinfo"
PODCAST_DIR = "podcasts"
PLAYBACK_MARGIN_S = 2


def _duration(path: Path) -> float:
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "default=noprint_wrappers=1:nokey=1", str(path)],
        capture_output=True, text=True, timeout=30,
    )
    return float(probe.stdout.strip())


def record_journal(
    slot: Slot,
    day: str,
    workdir: Path,
    manifests_dir: Path,
    bucket: str,
    stream_url: str = STREAM_URL,
    run: Callable = subprocess.run,
    convert: Callable[[Path], list[Path]] = split_at_pauses,
    upload: Callable = upload_to_s3,
    cleanup: Callable = cleanup_s3,
    duration_of: Callable[[Path], float] = _duration,
) -> Path:
    """Record one journal and return the path of its manifest."""
    name = f"{day}_{slot.name}"
    workdir.mkdir(parents=True, exist_ok=True)
    raw = workdir / f"{name}.mp3"
    cmd = [
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
        "-t", str(slot.duration_s), "-i", stream_url,
        "-map", "0:a", "-map_metadata", "-1", "-c", "copy", str(raw),
    ]
    logger.info("Recording %s (%ds) from %s", name, slot.duration_s, stream_url)
    result = run(cmd, capture_output=True, text=True, timeout=slot.duration_s + 120)
    if result.returncode != 0:
        raise RuntimeError(f"ffmpeg recording failed: {result.stderr}")

    chunks = convert(raw)
    entries = [
        {
            "url": upload(chunk, bucket, key=f"{S3_PREFIX}{name}-{i}.mp3"),
            "duration": duration_of(chunk),
        }
        for i, chunk in enumerate(chunks, start=1)
    ]
    cleanup(bucket, prefix=S3_PREFIX, keep_latest=S3_KEEP)
    for path in [raw, *chunks]:
        path.unlink(missing_ok=True)

    manifests_dir.mkdir(parents=True, exist_ok=True)
    for old in manifests_dir.glob("*.json"):
        if not old.name.startswith(day):
            old.unlink()
    manifest = manifests_dir / f"{name}.json"
    manifest.write_text(json.dumps({"name": name, "chunks": entries}), encoding="utf-8")
    logger.info("Journal %s ready (%d chunk(s))", name, len(entries))
    return manifest


def _podcast_chunks(manifests_dir: Path, name: str, day: str) -> list[dict]:
    path = manifests_dir / PODCAST_DIR / f"{name}.json"
    data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    if data.get("day") != day:
        logger.warning("No %s bulletin for %s", name, day)
        return []
    return data["chunks"]


def play_journal(
    manifests_dir: Path,
    day: str,
    publisher,
    sleep: Callable[[float], None] = time.sleep,
    sources: tuple[str, ...] = (JOURNAL_SOURCE,),
) -> str | None:
    """Play the day's bulletins in `sources` order; always fire DONE_EVENT at the end.

    Returns the name of the franceinfo journal played, if any.
    """
    latest = None
    chunks: list[dict] = []
    for source in sources:
        if source != JOURNAL_SOURCE:
            chunks += _podcast_chunks(manifests_dir, source, day)
            continue
        names = [p.stem for p in manifests_dir.glob("*.json")] if manifests_dir.exists() else []
        latest = pick_latest(names, day)
        if latest is None:
            logger.warning("No journal recorded for %s", day)
            continue
        data = json.loads((manifests_dir / f"{latest}.json").read_text(encoding="utf-8"))
        chunks += data["chunks"]
    for chunk in chunks:
        publisher.play_tts(f"<audio src='{chunk['url']}'/>")
        sleep(chunk["duration"] + PLAYBACK_MARGIN_S)
    logger.info("Radio played: %s (%d chunk(s))", ",".join(sources), len(chunks))
    publisher.fire_event(DONE_EVENT, {"journal": latest})
    return latest
