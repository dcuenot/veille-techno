"""franceinfo economy and sport bulletins, taken from Radio France podcasts.

These bulletins have no fixed, clean slot on the live stream, so unlike the journal
they are downloaded as published episodes, then go through the same Alexa pipeline.
"""
from __future__ import annotations

import calendar
import json
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

import feedparser
import requests

from src.publisher.s3 import upload_to_s3
from src.radio.journal import PODCAST_DIR, S3_PREFIX, _duration
from src.radio.split import split_at_pauses

logger = logging.getLogger(__name__)

FEED = "https://radiofrance-podcast.net/podcast09/podcast_{}.xml"
# Podcasts are mastered at various levels: normalise close to the journal's loudness.
LOUDNESS_FILTER = "loudnorm=I=-13:TP=-1.5"


@dataclass(frozen=True)
class PodcastSource:
    feeds: tuple[str, ...]
    max_age: timedelta | None  # None: published today


@dataclass(frozen=True)
class Episode:
    published: datetime
    url: str


SOURCES = {
    # "Le reveil de l'eco" (about 07:10) and "Le flash eco" (about 08:10 and 17:10).
    "eco": PodcastSource(
        feeds=(FEED.format("ae826161-8da1-46ee-b743-b0e4710ee833"),
               FEED.format("4585f34b-57e9-47f6-92d4-2431b9608c3c")),
        max_age=None,
    ),
    # "franceinfo sports": weekends only, online around 10:00.
    "sport": PodcastSource(
        feeds=(FEED.format("c13655ce-d124-4c18-b6e8-71d1db7b5ebb"),),
        max_age=timedelta(hours=24),
    ),
}


def pick_episode(episodes: list[Episode], now: datetime, max_age: timedelta | None) -> Episode | None:
    """Newest already-aired episode that is recent enough."""
    def fresh(e: Episode) -> bool:
        if e.published > now:
            return False
        if max_age is None:
            return e.published.astimezone(now.tzinfo).date() == now.date()
        return now - e.published <= max_age

    return max(filter(fresh, episodes), key=lambda e: e.published, default=None)


def _episodes(feed_url: str) -> list[Episode]:
    response = requests.get(feed_url, timeout=20)
    response.raise_for_status()
    return [
        Episode(datetime.fromtimestamp(calendar.timegm(e.published_parsed), tz=timezone.utc),
                e.enclosures[0].href)
        for e in feedparser.parse(response.content).entries
        if e.get("published_parsed") and e.get("enclosures")
    ]


def _download(url: str, path: Path) -> None:
    response = requests.get(url, timeout=60)
    response.raise_for_status()
    path.write_bytes(response.content)


def record_podcast(
    name: str,
    now: datetime,
    workdir: Path,
    manifests_dir: Path,
    bucket: str,
    episodes_of: Callable[[str], list[Episode]] = _episodes,
    download: Callable[[str, Path], None] = _download,
    convert: Callable[[Path], list[Path]] = lambda raw: split_at_pauses(raw, filters=LOUDNESS_FILTER),
    upload: Callable = upload_to_s3,
    duration_of: Callable[[Path], float] = _duration,
) -> Path | None:
    """Prepare the latest episode of source `name`; return its manifest, if any."""
    source = SOURCES[name]
    episodes = [e for feed in source.feeds for e in episodes_of(feed)]
    episode = pick_episode(episodes, now, source.max_age)
    if episode is None:
        logger.info("No recent %s episode", name)
        return None

    day = now.date().isoformat()
    manifest = manifests_dir / PODCAST_DIR / f"{name}.json"
    if manifest.exists():
        known = json.loads(manifest.read_text(encoding="utf-8"))
        if (known.get("day"), known.get("episode")) == (day, episode.url):
            return manifest

    workdir.mkdir(parents=True, exist_ok=True)
    raw = workdir / f"{day}_{name}.mp3"
    download(episode.url, raw)
    chunks = convert(raw)
    entries = [
        {"url": upload(chunk, bucket, key=f"{S3_PREFIX}{day}_{name}-{i}.mp3"),
         "duration": duration_of(chunk)}
        for i, chunk in enumerate(chunks, start=1)
    ]
    for path in [raw, *chunks]:
        path.unlink(missing_ok=True)

    manifest.parent.mkdir(parents=True, exist_ok=True)
    manifest.write_text(json.dumps({"day": day, "episode": episode.url, "chunks": entries}),
                        encoding="utf-8")
    logger.info("Podcast %s ready (%d chunk(s))", name, len(entries))
    return manifest
