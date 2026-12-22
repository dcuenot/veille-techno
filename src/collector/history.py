"""What earlier runs remember: stories already told, and sources gone silent."""
from __future__ import annotations

import json
import logging
from datetime import date, timedelta
from pathlib import Path

from src.collector.base import Article
from src.collector.dedup import headline
from src.files import write_json_atomic

logger = logging.getLogger(__name__)

TOLD_DAYS = 4  # longer than the collection window
SILENT_DAYS = 7


def _load(path: Path, default):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default
    except (OSError, ValueError):
        logger.warning("Unreadable %s, starting over", path, exc_info=True)
        return default
    return data if isinstance(data, type(default)) else default


def _normalised(text: str) -> str:
    return " ".join(text.casefold().split())


def _told_entries(path: Path) -> list[dict]:
    return [e for e in _load(path, []) if isinstance(e, dict) and {"day", "url", "headline"} <= e.keys()]


def drop_told(articles: list[Article], path: Path, today: date) -> list[Article]:
    """Articles that no briefing of an earlier day has told.

    Same URL or same headline: a fuzzy match over several days would also drop
    the next release of a series. Today's entries are ignored, so that preparing
    again gives the same choice.
    """
    told = [e for e in _told_entries(path) if e["day"] != today.isoformat()]
    urls = {e["url"] for e in told}
    headlines = {_normalised(e["headline"]) for e in told} - {""}
    return [a for a in articles if a.url not in urls and _normalised(headline(a)) not in headlines]


def remember_told(articles: list[Article], path: Path, today: date) -> None:
    oldest = (today - timedelta(days=TOLD_DAYS)).isoformat()
    kept = [e for e in _told_entries(path) if oldest <= e["day"] < today.isoformat()]
    kept += [{"day": today.isoformat(), "url": a.url, "headline": headline(a)} for a in articles]
    write_json_atomic(path, kept)


def silent_sources(counts: dict[str, int], path: Path, today: date) -> list[str]:
    """Sources to report: nothing for SILENT_DAYS, reported again that long after."""
    state = _load(path, {})
    silent = []
    for name, count in counts.items():
        entry = state.get(name)
        if count or not isinstance(entry, dict) or "since" not in entry:
            state[name] = entry = {"since": today.isoformat()}
        if (today - date.fromisoformat(entry["since"])).days < SILENT_DAYS:
            continue
        reported = entry.get("reported")
        if reported is None or (today - date.fromisoformat(reported)).days >= SILENT_DAYS:
            entry["reported"] = today.isoformat()
            silent.append(name)
    write_json_atomic(path, {name: state[name] for name in counts})
    return silent
