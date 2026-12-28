"""Run one text-only turn through the `claude` CLI, billed to a Claude subscription.

Same approach as baymax's coach-runner: `claude -p` authenticated by
CLAUDE_CODE_OAUTH_TOKEN (from `claude setup-token`). The child gets no tool, no session
on disk, a deadline, and only an allow-list of environment variables. MAX_THINKING_TOKENS=0
turns thinking off on Haiku 4.5; the newer models think adaptively whatever it says.
The token only works with the `claude` binary, never as an API key.
"""
from __future__ import annotations

import json
import logging
import os
import subprocess
import tempfile

logger = logging.getLogger(__name__)

# Variables the child may inherit; everything else (AWS keys, HA token...) is dropped.
CHILD_ENV = (
    "PATH", "HOME", "LANG", "LC_ALL", "TZ",
    "HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY", "https_proxy", "http_proxy", "no_proxy",
    "NODE_EXTRA_CA_CERTS", "SSL_CERT_FILE", "SSL_CERT_DIR",
    "DISABLE_UPDATES", "DISABLE_AUTOUPDATER",
)

DEFAULT_TIMEOUT_S = 300

# Set on the current model families, whose default effort differs from one to the next.
EFFORT = "medium"
EFFORT_MODELS = ("claude-haiku-5", "claude-sonnet-5", "claude-opus-5")


def supports_effort(model: str) -> bool:
    return model.startswith(EFFORT_MODELS)


class ClaudeCliError(RuntimeError):
    """The CLI could not produce a result (not found, timeout, exit code, error result)."""


def classify_error(text: str) -> str:
    low = text.lower()
    if any(w in low for w in ("oauth", "invalid api key", "/login", "not authenticated",
                              "authentication_error", "unauthorized")):
        return "not_authenticated"
    if any(w in low for w in ("usage limit", "rate limit", "rate_limit", "too many requests")):
        return "rate_limited"
    return "error"


def ask_claude_cli(
    system: str,
    user: str,
    model: str,
    oauth_token: str,
    executable: str = "claude",
    timeout_s: int = DEFAULT_TIMEOUT_S,
) -> str:
    """Return the final text of one `claude -p` turn, or raise ClaudeCliError."""
    env = {k: v for k, v in os.environ.items() if k in CHILD_ENV}
    env["CLAUDE_CODE_OAUTH_TOKEN"] = oauth_token
    env["MAX_THINKING_TOKENS"] = "0"
    env.setdefault("DISABLE_AUTOUPDATER", "1")

    cmd = [
        executable, "-p",
        "--output-format", "json",
        "--tools", "",
        "--no-session-persistence",
        "--disable-slash-commands",
        "--model", model,
        "--system-prompt", system,
    ]
    if supports_effort(model):
        cmd += ["--effort", EFFORT]
    try:
        with tempfile.TemporaryDirectory(prefix="veille-claude-") as workdir:
            proc = subprocess.run(
                cmd,
                input=user,
                capture_output=True,
                text=True,
                timeout=timeout_s,
                env=env,
                cwd=workdir,
            )
    except FileNotFoundError as e:
        raise ClaudeCliError(f"claude not started: {e}") from e
    except subprocess.TimeoutExpired as e:
        raise ClaudeCliError(f"claude timed out after {timeout_s} s") from e

    if proc.returncode != 0:
        logger.debug("claude stderr: %.300s", proc.stderr)
        raise ClaudeCliError(f"claude exited with status {proc.returncode}")

    try:
        result = json.loads(proc.stdout)
    except json.JSONDecodeError as e:
        raise ClaudeCliError("claude printed no JSON result") from e
    if isinstance(result, list):  # some versions print the event list
        result = next((r for r in reversed(result) if r.get("type") == "result"), {})

    text = str(result.get("result") or "").strip()
    if result.get("is_error"):
        # The text can quote anything: log only its class.
        raise ClaudeCliError(f"claude reported an error: {classify_error(text)}")
    if not text:
        raise ClaudeCliError("claude printed an empty result")
    return text
