from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass
from datetime import datetime
from zoneinfo import ZoneInfo

import anthropic

from src.collector.base import Article
from src.editor.claude_cli import EFFORT, ClaudeCliError, ask_claude_cli, supports_effort
from src.weather.forecast import WeatherData

logger = logging.getLogger(__name__)

SYSTEM_PROMPT = """Tu es un presentateur de briefing matinal francophone. Ton ton est informe, accessible et naturel.

Tu recois une liste d'articles et des donnees meteo. Tu dois produire un briefing audio structure en segments JSON.

REGLES :
- Phrases courtes, adaptees a l'oral (pas de lecture)
- Pas de jargon non explique
- Pas d'URLs
- Transitions naturelles entre les sujets
- Le briefing doit durer environ 10 a 15 minutes a la lecture
- Les articles marques [PRIORITAIRE] proviennent de sources de confiance (curation humaine). Privilegie-les dans ta selection tech, sauf s'ils sont redondants avec d'autres articles deja selectionnes.

FORMAT DE SORTIE (JSON strict) :
{
  "segments": [
    {"type": "intro", "text": "Bonjour, c'est [jour] [date], voici votre briefing du matin."},
    {"type": "weather", "text": "Cote meteo a [ville], [conditions]."},
    {"type": "news", "article": 4, "section": "general", "text": "Dans l'essentiel aujourd'hui. [transition et resume du 1er sujet actu generale]"},
    {"type": "news", "article": 9, "section": "general", "text": "[transition et resume du 2e sujet actu generale]"},
    {"type": "news", "article": 2, "section": "tech", "text": "Cote tech maintenant. [transition et resume du 1er sujet tech]"},
    {"type": "news", "article": 7, "section": "tech", "text": "[transition et resume du 2e sujet tech]"},
    {"type": "outro", "text": "Bonne journee, et a demain."}
  ]
}

IMPORTANT : Chaque article doit etre dans son propre segment "news" (un segment = un sujet). Cela permet d'inserer des pauses entre les sujets.

IMPORTANT : Dans chaque segment "news", "article" est le numero, dans la liste recue, de l'article resume, et "section" vaut "general" pour l'actualite generale ou "tech".

IMPORTANT : Retourne UNIQUEMENT du JSON valide, sans commentaire ni markdown."""

MAX_RETRIES = 2


@dataclass(frozen=True)
class BriefingSegment:
    type: str  # "intro", "weather", "news", "outro"
    text: str
    article: int | None = None  # for news: number of the article in the prompt, from 1
    section: str = ""  # for news: "general" or "tech"


def section_pause_after(segments: list[BriefingSegment], index: int) -> bool:
    """Whether a section ends after segment `index`: before the tech news and before the outro."""
    if index + 1 >= len(segments):
        return False
    after = segments[index + 1]
    if after.type == "outro":
        return True
    return after.section == "tech" and segments[index].section != "tech"


def generate_briefing(
    articles: list[Article],
    weather: WeatherData | None,
    api_key: str,
    model: str,
    max_general_news: int,
    max_tech_news: int,
    oauth_token: str = "",
    fallback_model: str = "",
) -> list[BriefingSegment]:
    """Generate editorialized briefing segments.

    With `oauth_token`, the `claude` CLI (subscription) is tried first; if it fails and
    `api_key` is set, the Anthropic API takes over (with `fallback_model` if given) so the
    morning briefing is never lost.
    """
    use_cli = bool(oauth_token)
    api_model = model

    user_content = _build_user_prompt(
        articles, weather, max_general_news, max_tech_news
    )

    for attempt in range(MAX_RETRIES):
        try:
            text = None
            if use_cli:
                try:
                    text = ask_claude_cli(SYSTEM_PROMPT, user_content, model, oauth_token)
                except ClaudeCliError as e:
                    if not api_key:
                        raise RuntimeError(f"Claude CLI failed and no API key: {e}") from e
                    logger.warning("Claude CLI failed (%s) — falling back to the API", e)
                    use_cli = False
                    api_model = fallback_model or model
            if text is None:
                client = anthropic.Anthropic(api_key=api_key)
                message = _create_message(client, api_model, user_content)
                if message.stop_reason == "refusal":
                    logger.warning("%s declined the request", api_model)
                    if fallback_model and api_model != fallback_model:
                        api_model = fallback_model
                        message = _create_message(client, api_model, user_content)
                # A thinking block may come before the text one.
                text = [b.text for b in message.content if b.type == "text"][0]
            raw = _extract_json(text)
            data = json.loads(raw)
            return [
                BriefingSegment(type=s["type"], text=s["text"], article=_article_number(s),
                                section=str(s.get("section", "")))
                for s in data["segments"]
            ]
        except (json.JSONDecodeError, KeyError, IndexError, anthropic.APIError) as e:
            logger.warning(
                "Briefing error (attempt %d): %s — raw response: %.200s",
                attempt + 1, e, raw if "raw" in dir() else "N/A",
            )
            if attempt < MAX_RETRIES - 1:
                time.sleep(2 ** attempt)

    raise RuntimeError("Failed to generate briefing after retries")


def _create_message(client: anthropic.Anthropic, model: str, user_content: str):
    params: dict = {
        "model": model,
        # Thinking models count their reasoning against this limit.
        "max_tokens": 16000,
        "system": SYSTEM_PROMPT,
        "messages": [{"role": "user", "content": user_content}],
    }
    if supports_effort(model):
        params["output_config"] = {"effort": EFFORT}
    if model.startswith("claude-sonnet-5-6"):
        # A request this model declines is retried server-side on an earlier Sonnet.
        return client.beta.messages.create(
            **params, betas=["server-side-fallback-2026-07-01"], fallbacks="default"
        )
    return client.messages.create(**params)


def _article_number(segment: dict) -> int | None:
    number = segment.get("article")
    return number if type(number) is int else None


def _extract_json(text: str) -> str:
    """Strip markdown code fences if present."""
    stripped = text.strip()
    match = re.search(r"```(?:json)?\s*\n?(.*?)```", stripped, re.DOTALL)
    if match:
        return match.group(1).strip()
    return stripped


def _build_user_prompt(
    articles: list[Article],
    weather: WeatherData | None,
    max_general_news: int,
    max_tech_news: int,
) -> str:
    now = datetime.now(ZoneInfo("Europe/Paris"))
    parts = [
        f"Date : {now.strftime('%A %d %B %Y')}",
        "",
    ]

    if weather:
        parts.append("METEO :")
        parts.append(f"  Ville : {weather.city}")
        parts.append(f"  Conditions : {weather.description}")
        parts.append(
            f"  Temperature : {weather.temp_current:.0f} C "
            f"(min {weather.temp_min:.0f} C, max {weather.temp_max:.0f} C)"
        )
        parts.append("")
    else:
        parts.append("METEO : non disponible (omets le segment meteo)")
        parts.append("")

    parts.append(
        f"ARTICLES (selectionne {max_general_news} actu generale "
        f"+ {max_tech_news} tech) :"
    )
    parts.append("")

    # Sources with human curation get priority tag
    priority_sources = {"NowTech TV"}

    for i, article in enumerate(articles, 1):
        priority_tag = " [PRIORITAIRE]" if article.source in priority_sources else ""
        parts.append(
            f"{i}. [{article.category}] [{article.source}]{priority_tag} {article.title}"
        )
        parts.append(f"   Date : {article.published_at.isoformat()}")
        parts.append(f"   Resume : {article.summary}")
        parts.append("")

    return "\n".join(parts)
