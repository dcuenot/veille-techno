"""play: read today's briefing on the speakers."""
from __future__ import annotations

import json
import logging
import time
from pathlib import Path

from src.commands.common import ha_publisher, setup_logging, today
from src.commands.prepare import BRIEFING_MANIFEST
from src.config import load_config

logger = logging.getLogger(__name__)

PLAY_DONE_EVENT = "veille_techno_play_done"
NO_BRIEFING_MESSAGE = "Pas de briefing ce matin."
NO_BRIEFING_SPEECH_S = 5  # let the sentence end before the music starts
PART_GAP_S = 3  # Alexa takes a moment to start: the next part must not cut the end of this one


def _read_briefing(manifest: Path, day: str) -> list[tuple[str, float]] | None:
    """(URL, seconds) of each part of the briefing prepared on `day`, or None."""
    try:
        data = json.loads(manifest.read_text(encoding="utf-8"))
        if data["day"] != day:
            logger.error("The last briefing is from %s, not %s", data["day"], day)
            return None
        urls = [str(u) for u in data["urls"]]
        durations = [float(d) for d in data.get("durations", [])]
        if len(durations) != len(urls):
            # A manifest from before the parts had their own length: send them together.
            durations = [0.0] * (len(urls) - 1) + [float(data["duration"])]
    except (OSError, ValueError, KeyError, TypeError) as error:
        logger.error("No usable briefing at %s: %s", manifest, error)
        return None
    return list(zip(urls, durations, strict=True)) or None


def play_briefing(config_path: Path, entities: tuple[str, ...] = ()) -> None:
    """Play today's briefing via notify.alexa_media audio tags.

    PLAY_DONE_EVENT is always fired, at once when nothing could be played, so that
    the Home Assistant automations chained to it still run.
    """
    settings = load_config(config_path)
    setup_logging(settings)

    if not entities:
        logger.error("No entities specified — use --entities or play:entity1,entity2")
        return

    publisher = ha_publisher(settings, entities)
    played, ok = 0, False
    try:
        briefing = _read_briefing(Path(settings.publisher.ha_media_dir) / BRIEFING_MANIFEST, today())
        if briefing is None:
            publisher.notify_failure("Aucun briefing du jour à lire")
            if publisher.play_tts(NO_BRIEFING_MESSAGE):
                time.sleep(NO_BRIEFING_SPEECH_S)
            return
        # One part at a time: sent all at once, the speaker drops the later ones.
        for url, seconds in briefing:
            if not publisher.play_tts(f"<audio src='{url}'/>"):
                publisher.notify_failure("La lecture du briefing a échoué")
                return
            played += 1
            logger.info("Chunk %d/%d triggered", played, len(briefing))
            if seconds:
                time.sleep(seconds + PART_GAP_S)
        ok = True
    finally:
        publisher.fire_event(PLAY_DONE_EVENT, {"chunks": played, "ok": ok})
        logger.info("Play over (ok: %s), event fired", ok)
