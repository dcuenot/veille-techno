"""Veille Techno command line: python -m src <command>."""
from __future__ import annotations

import argparse
import os
from pathlib import Path

from src.commands.check import run_check
from src.commands.play import play_briefing
from src.commands.prepare import DEFAULT_BUDGET_MIN, run_pipeline
from src.commands.radio import radio_play, radio_record
from src.radio.journal import JOURNAL_SOURCE


def _list(text: str) -> tuple[str, ...]:
    return tuple(part.strip() for part in text.split(",") if part.strip())


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m src", description="Veille Techno briefing")
    parser.add_argument(
        "--options", type=Path, default=Path(os.environ.get("OPTIONS_FILE", "/data/options.json")),
        help="Add-on options, as JSON",
    )
    commands = parser.add_subparsers(dest="command", required=True)

    prepare = commands.add_parser("prepare", help="Prepare today's briefing")
    prepare.add_argument(
        "--budget-minutes", type=float, default=DEFAULT_BUDGET_MIN,
        help="Time allowed to Voxtral before falling back to Polly",
    )

    play = commands.add_parser("play", help="Play today's briefing")
    play.add_argument("--entities", type=_list, required=True, help="Comma-separated media_player ids")

    record = commands.add_parser("radio-record", help="Record the bulletins starting now")
    listen = commands.add_parser("radio-play", help="Play today's bulletins")
    listen.add_argument("--entities", type=_list, required=True, help="Comma-separated media_player ids")
    for command in (record, listen):
        command.add_argument(
            "--sources", type=_list, default=(JOURNAL_SOURCE,), help="In order: franceinfo, eco, sport"
        )

    commands.add_parser("check", help="Try every service and report in Home Assistant")
    return parser


def main(argv: list[str] | None = None) -> None:
    args = _parser().parse_args(argv)
    if args.command == "prepare":
        run_pipeline(args.options, budget_min=args.budget_minutes)
    elif args.command == "play":
        play_briefing(args.options, entities=args.entities)
    elif args.command == "radio-record":
        for source in args.sources:
            radio_record(args.options, source)
    elif args.command == "radio-play":
        radio_play(args.options, entities=args.entities, sources=args.sources)
    else:
        run_check(args.options)


if __name__ == "__main__":
    main()
