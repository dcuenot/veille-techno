"""radio-record and radio-play: the franceinfo bulletins."""
from __future__ import annotations

import logging
from datetime import datetime
from pathlib import Path

from src.commands.common import PARIS, ha_publisher, setup_logging
from src.config import load_config
from src.radio.journal import JOURNAL_SOURCE, play_journal, record_journal
from src.radio.podcast import record_podcast
from src.radio.slots import slot_for

logger = logging.getLogger(__name__)


def radio_record(config_path: Path, source: str = JOURNAL_SOURCE) -> None:
    """Prepare one bulletin.

    franceinfo: record the journal starting now (called at HH:59:50 / HH:29:50).
    eco, sport: fetch the latest published episode.
    """
    settings = load_config(config_path)
    setup_logging(settings)
    now = datetime.now(PARIS)
    workdir = Path(settings.audio.output_dir) / "radio"
    manifests_dir = Path(settings.publisher.ha_media_dir) / "radio"
    publisher = ha_publisher(settings)
    if source != JOURNAL_SOURCE:
        try:
            record_podcast(
                source, now, workdir=workdir, manifests_dir=manifests_dir, bucket=settings.publisher.s3_bucket
            )
        except Exception:
            logger.error("Fetching the %s bulletin failed", source, exc_info=True)
            publisher.notify_failure(f"La récupération du flash {source} a échoué")
        return
    slot = slot_for(now)
    if slot is None:
        logger.warning("No franceinfo journal starts around %s, nothing to record", now.strftime("%H:%M:%S"))
        publisher.notify_failure(f"Journal non enregistré : commande reçue à {now:%H:%M}, hors créneau")
        return
    try:
        record_journal(
            slot,
            now.date().isoformat(),
            workdir=workdir,
            manifests_dir=manifests_dir,
            bucket=settings.publisher.s3_bucket,
        )
    except Exception:
        logger.error("Recording of journal %s failed", slot.name, exc_info=True)
        publisher.notify_failure(f"L'enregistrement du journal de {slot.name[:2]}h{slot.name[2:]} a échoué")


def radio_play(
    config_path: Path, entities: tuple[str, ...], sources: tuple[str, ...] = (JOURNAL_SOURCE,)
) -> None:
    """Play today's bulletins on the given Echo entities."""
    settings = load_config(config_path)
    setup_logging(settings)
    publisher = ha_publisher(settings, entities)
    play_journal(
        Path(settings.publisher.ha_media_dir) / "radio",
        datetime.now(PARIS).date().isoformat(),
        publisher,
        sources=sources,
    )
