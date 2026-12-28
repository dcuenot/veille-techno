import json
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

import pytest

from src.collector.base import Article
from src.editor.briefing import _create_message, generate_briefing
from src.weather.forecast import WeatherData


def _make_articles(count: int, category: str = "tech") -> list[Article]:
    return [
        Article(
            title=f"Article {i}",
            source=f"Source {i}",
            url=f"https://example.com/{i}",
            published_at=datetime(2026, 3, 12, tzinfo=timezone.utc),
            summary=f"Summary of article {i}.",
        )
        for i in range(count)
    ]


MOCK_RESPONSE_SEGMENTS = [
    {"type": "intro", "text": "Bonjour, c'est mercredi 12 mars 2026."},
    {"type": "weather", "text": "Cote meteo, ciel degage, 12 degres."},
    {"type": "news", "text": "Dans l'essentiel aujourd'hui..."},
    {"type": "news", "text": "Cote tech maintenant..."},
    {"type": "outro", "text": "Bonne journee et a demain."},
]


@patch("src.editor.briefing.anthropic.Anthropic")
def test_generate_briefing_returns_segments(mock_anthropic_cls: MagicMock):
    mock_client = MagicMock()
    mock_anthropic_cls.return_value = mock_client
    mock_message = MagicMock()
    mock_message.content = [
        MagicMock(type="text", text=json.dumps({"segments": MOCK_RESPONSE_SEGMENTS}))
    ]
    mock_client.messages.create.return_value = mock_message

    weather = WeatherData(
        city="Paris",
        description="ciel degage",
        temp_current=12.0,
        temp_min=8.0,
        temp_max=16.0,
    )

    articles = _make_articles(15)
    segments = generate_briefing(
        articles=articles,
        weather=weather,
        api_key="test-key",
        model="claude-haiku-5-5",
        max_general_news=5,
        max_tech_news=10,
    )

    assert len(segments) == 5
    assert segments[0].type == "intro"
    assert segments[-1].type == "outro"
    mock_client.messages.create.assert_called_once()


@patch("src.editor.briefing.anthropic.Anthropic")
def test_generate_briefing_without_weather(mock_anthropic_cls: MagicMock):
    mock_client = MagicMock()
    mock_anthropic_cls.return_value = mock_client
    segments_no_weather = [
        {"type": "intro", "text": "Bonjour."},
        {"type": "news", "text": "Les news..."},
        {"type": "outro", "text": "A demain."},
    ]
    mock_message = MagicMock()
    mock_message.content = [
        MagicMock(type="text", text=json.dumps({"segments": segments_no_weather}))
    ]
    mock_client.messages.create.return_value = mock_message

    articles = _make_articles(10)
    segments = generate_briefing(
        articles=articles,
        weather=None,
        api_key="test-key",
        model="claude-haiku-5-5",
        max_general_news=5,
        max_tech_news=10,
    )

    assert len(segments) == 3
    assert all(s.type != "weather" for s in segments)


@patch("src.editor.briefing.anthropic.Anthropic")
def test_the_cited_article_is_read_from_each_segment(mock_anthropic_cls: MagicMock):
    answer = {"segments": [
        {"type": "news", "article": 3, "section": "tech", "text": "a"},
        {"type": "news", "article": "4", "text": "b"},
    ]}
    mock_anthropic_cls.return_value.messages.create.return_value = MagicMock(
        content=[MagicMock(type="text", text=json.dumps(answer))]
    )

    segments = generate_briefing(
        articles=_make_articles(10), weather=None, api_key="k", model="m", max_general_news=5, max_tech_news=10
    )

    assert [s.article for s in segments] == [3, None]
    assert [s.section for s in segments] == ["tech", ""]


@pytest.mark.parametrize(
    ("model", "effort", "beta"),
    [
        ("claude-haiku-4-5-20251001", None, False),
        ("claude-haiku-5-5", {"effort": "medium"}, False),
        ("claude-sonnet-5-6", {"effort": "medium"}, True),
    ],
)
def test_api_request_depends_on_the_model(model: str, effort: dict | None, beta: bool):
    client = MagicMock()

    _create_message(client, model, "articles")

    used, unused = client.messages, client.beta.messages
    if beta:
        used, unused = unused, used
    unused.create.assert_not_called()
    params = used.create.call_args.kwargs
    assert params.get("output_config") == effort
    assert params.get("fallbacks") == ("default" if beta else None)
    assert params.get("betas") == (["server-side-fallback-2026-07-01"] if beta else None)


@patch("src.editor.briefing.anthropic.Anthropic")
def test_a_refused_request_goes_to_the_fallback_model(mock_anthropic_cls: MagicMock):
    client = mock_anthropic_cls.return_value
    client.messages.create.return_value = MagicMock(stop_reason="refusal", content=[])
    answer = json.dumps({"segments": MOCK_RESPONSE_SEGMENTS})
    client.beta.messages.create.return_value = MagicMock(content=[MagicMock(type="text", text=answer)])

    segments = generate_briefing(
        articles=_make_articles(3), weather=None, api_key="k", model="claude-haiku-5-5",
        max_general_news=5, max_tech_news=10, fallback_model="claude-sonnet-5-6",
    )

    assert len(segments) == len(MOCK_RESPONSE_SEGMENTS)
    assert client.beta.messages.create.call_args.kwargs["model"] == "claude-sonnet-5-6"
