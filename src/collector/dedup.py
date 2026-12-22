from __future__ import annotations

from rapidfuzz.fuzz import token_sort_ratio

from src.collector.base import Article

SIMILARITY_THRESHOLD = 80


def headline(article: Article) -> str:
    """What two articles are compared on: the title, or the summary of untitled posts."""
    return article.title or article.summary


def same_story(a: str, b: str) -> bool:
    return bool(a and b) and token_sort_ratio(a, b) >= SIMILARITY_THRESHOLD


def deduplicate(articles: list[Article]) -> list[Article]:
    """Remove duplicate articles by URL and fuzzy headline matching."""
    seen_urls: set[str] = set()
    headlines: list[str] = []
    result: list[Article] = []

    for article in articles:
        if article.url in seen_urls:
            continue
        if any(same_story(headline(article), existing) for existing in headlines):
            continue

        seen_urls.add(article.url)
        headlines.append(headline(article))
        result.append(article)

    return result
