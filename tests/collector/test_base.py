from dataclasses import FrozenInstanceError
from datetime import datetime, timezone

import pytest

from src.collector.base import Article


def test_article_creation():
    article = Article(
        title="Test Article",
        source="Test Source",
        url="https://example.com/article",
        published_at=datetime(2026, 3, 12, 10, 0, tzinfo=timezone.utc),
        summary="This is a test summary.",
    )
    assert article.title == "Test Article"
    assert article.source == "Test Source"
    assert article.url == "https://example.com/article"


def test_article_summary_truncation():
    long_summary = "A" * 600
    article = Article(
        title="Test",
        source="Test",
        url="https://example.com",
        published_at=datetime(2026, 3, 12, tzinfo=timezone.utc),
        summary=long_summary,
    )
    assert len(article.summary) <= 500


def test_article_is_immutable():
    article = Article(
        title="Test",
        source="Test",
        url="https://example.com",
        published_at=datetime(2026, 3, 12, tzinfo=timezone.utc),
        summary="Summary",
    )
    with pytest.raises(FrozenInstanceError):
        article.title = "Changed"


def test_markup_is_removed_before_the_summary_is_cut():
    markup = '<p class="%s">Texte &amp; suite</p><script>var a = 1 < 2;</script> <b>fin</b>' % ("x" * 600)
    article = Article(title="t", source="s", url="u", published_at=datetime.now(timezone.utc), summary=markup)

    assert article.summary == "Texte & suite fin"
