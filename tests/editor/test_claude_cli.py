import json
import stat
import subprocess
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

import pytest

from src.collector.base import Article
from src.editor.briefing import generate_briefing
from src.editor.claude_cli import ClaudeCliError, ask_claude_cli, classify_error

SEGMENTS = {"segments": [{"type": "intro", "text": "Bonjour"}, {"type": "outro", "text": "Bye"}]}


def _fake_cli(tmp_path, body: str):
    path = tmp_path / "claude"
    path.write_text("#!/bin/sh\n" + body)
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return str(path)


def _articles():
    return [Article(title="A", source="S", url="u", category="tech",
                    published_at=datetime(2026, 3, 12, tzinfo=timezone.utc), summary="s")]


def test_returns_result_text(tmp_path):
    exe = _fake_cli(tmp_path, 'echo \'{"type":"result","is_error":false,"result":"hello"}\'')
    assert ask_claude_cli("sys", "user", "m", "tok", executable=exe) == "hello"


def test_passes_token_and_drops_other_secrets(tmp_path, monkeypatch):
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "leak")
    exe = _fake_cli(
        tmp_path,
        'printf \'{"result":"%s|%s|%s"}\' "$CLAUDE_CODE_OAUTH_TOKEN" "$AWS_SECRET_ACCESS_KEY" "$(cat)"',
    )
    assert ask_claude_cli("sys", "the user text", "m", "tok-1", executable=exe) == "tok-1||the user text"


def test_error_result_raises_without_leaking_text(tmp_path):
    exe = _fake_cli(tmp_path, 'echo \'{"is_error":true,"result":"OAuth token has expired sk-secret"}\'')
    with pytest.raises(ClaudeCliError) as e:
        ask_claude_cli("s", "u", "m", "t", executable=exe)
    assert "not_authenticated" in str(e.value) and "sk-secret" not in str(e.value)


def test_nonzero_exit_and_missing_binary(tmp_path):
    exe = _fake_cli(tmp_path, "exit 3")
    with pytest.raises(ClaudeCliError):
        ask_claude_cli("s", "u", "m", "t", executable=exe)
    with pytest.raises(ClaudeCliError):
        ask_claude_cli("s", "u", "m", "t", executable=str(tmp_path / "nope"))


def test_timeout(tmp_path):
    exe = _fake_cli(tmp_path, "sleep 5")
    with pytest.raises(ClaudeCliError):
        ask_claude_cli("s", "u", "m", "t", executable=exe, timeout_s=1)


def test_classify_error():
    assert classify_error("Claude AI usage limit reached") == "rate_limited"
    assert classify_error("boom") == "error"


@patch("src.editor.briefing.ask_claude_cli")
@patch("src.editor.briefing.anthropic.Anthropic")
def test_briefing_uses_cli_when_token_set(api_cls, cli):
    cli.return_value = json.dumps(SEGMENTS)
    out = generate_briefing(_articles(), None, "key", "m", 1, 1, oauth_token="tok")
    assert [s.type for s in out] == ["intro", "outro"]
    api_cls.assert_not_called()


@patch("src.editor.briefing.ask_claude_cli", side_effect=ClaudeCliError("usage limit"))
@patch("src.editor.briefing.anthropic.Anthropic")
def test_briefing_falls_back_to_api(api_cls, cli):
    api_cls.return_value.messages.create.return_value = MagicMock(
        content=[MagicMock(type="text", text=json.dumps(SEGMENTS))]
    )
    out = generate_briefing(_articles(), None, "key", "m", 1, 1, oauth_token="tok")
    assert len(out) == 2
    api_cls.return_value.messages.create.assert_called_once()


@patch("src.editor.briefing.ask_claude_cli", side_effect=ClaudeCliError("x"))
def test_briefing_cli_failure_without_api_key_raises(cli):
    with pytest.raises(RuntimeError):
        generate_briefing(_articles(), None, "", "m", 1, 1, oauth_token="tok")


@patch("src.editor.briefing.ask_claude_cli", side_effect=ClaudeCliError("x"))
@patch("src.editor.briefing.anthropic.Anthropic")
def test_fallback_uses_fallback_model_and_skips_thinking_block(api_cls, cli):
    create = api_cls.return_value.messages.create
    create.return_value = MagicMock(content=[
        MagicMock(spec=["type", "thinking"], type="thinking"),
        MagicMock(type="text", text=json.dumps(SEGMENTS)),
    ])
    out = generate_briefing(_articles(), None, "key", "opus", 1, 1,
                            oauth_token="tok", fallback_model="sonnet")
    assert len(out) == 2
    assert cli.call_args.args[2] == "opus"
    assert create.call_args.kwargs["model"] == "sonnet"


@patch("src.editor.briefing.anthropic.Anthropic")
def test_api_only_keeps_editor_model(api_cls):
    create = api_cls.return_value.messages.create
    create.return_value = MagicMock(content=[MagicMock(type="text", text=json.dumps(SEGMENTS))])
    generate_briefing(_articles(), None, "key", "opus", 1, 1, fallback_model="sonnet")
    assert create.call_args.kwargs["model"] == "opus"


def test_editor_config_defaults_fallback_model():
    from src.config import EditorConfig
    assert EditorConfig("m", 1, 1).fallback_model == "claude-sonnet-5-6"


def test_effort_is_set_only_on_models_that_take_it(monkeypatch):
    commands = []

    def fake_run(cmd, **kwargs):
        commands.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout='{"result": "ok"}', stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    ask_claude_cli("s", "u", "claude-haiku-4-5-20251001", "token")
    ask_claude_cli("s", "u", "claude-haiku-5-5", "token")

    assert "--effort" not in commands[0]
    assert commands[1][commands[1].index("--effort") + 1] == "medium"
