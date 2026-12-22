from __future__ import annotations

import html
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime

MAX_SUMMARY_LENGTH = 500
_NOT_TEXT = re.compile(r"<(script|style)\b.*?</\1\s*>|<!--.*?-->|</?[a-zA-Z][^<>]*>", re.DOTALL | re.IGNORECASE)


def plain_text(markup: str) -> str:
    """Text of an HTML fragment, on one line."""
    return " ".join(html.unescape(_NOT_TEXT.sub(" ", markup)).split())


@dataclass(frozen=True)
class Article:
    title: str
    source: str
    url: str
    published_at: datetime
    summary: str
    category: str = ""

    def __post_init__(self) -> None:
        # Markup is removed first, so that the limit applies to text only.
        object.__setattr__(self, "summary", plain_text(self.summary)[:MAX_SUMMARY_LENGTH])


class Source(ABC):
    """Base class for all news sources."""

    def __init__(self, name: str, category: str, timeout: int = 15) -> None:
        self.name = name
        self.category = category
        self.timeout = timeout

    @abstractmethod
    def fetch(self) -> list[Article]:
        """Fetch articles from this source. Returns empty list on failure."""
        ...
