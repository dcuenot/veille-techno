#!/bin/bash
set -e

echo "=== Veille Techno add-on starting ==="

# Overridable so the tests can run this script outside the container.
OPTIONS_FILE="${OPTIONS_FILE:-/data/options.json}"
APP_DIR="${APP_DIR:-/app}"
MEDIA_DIR="${MEDIA_DIR:-/media/veille-techno}"

# Read options via jq
ANTHROPIC_API_KEY=$(jq -r '.anthropic_api_key // ""' "$OPTIONS_FILE")
AWS_ACCESS_KEY_ID=$(jq -r '.aws_access_key_id // ""' "$OPTIONS_FILE")
AWS_SECRET_ACCESS_KEY=$(jq -r '.aws_secret_access_key // ""' "$OPTIONS_FILE")
AWS_DEFAULT_REGION=$(jq -r '.aws_default_region // "eu-west-3"' "$OPTIONS_FILE")
OWM_API_KEY=$(jq -r '.owm_api_key // ""' "$OPTIONS_FILE")
CLAUDE_CODE_OAUTH_TOKEN=$(jq -r '.claude_oauth_token // ""' "$OPTIONS_FILE")
GEMINI_API_KEY=$(jq -r '.gemini_api_key // ""' "$OPTIONS_FILE")
export ANTHROPIC_API_KEY
export CLAUDE_CODE_OAUTH_TOKEN
export AWS_ACCESS_KEY_ID
export AWS_SECRET_ACCESS_KEY
export AWS_DEFAULT_REGION
export OWM_API_KEY
export GEMINI_API_KEY

# HA API access via Supervisor (auto-injected)
export HA_URL="http://supervisor/core"
export HA_TOKEN="${SUPERVISOR_TOKEN}"

# The rest of the options is read by the application itself.
export OPTIONS_FILE APP_DIR MEDIA_DIR
mkdir -p "${APP_DIR}/output" "${APP_DIR}/logs" "${MEDIA_DIR}"

echo "Listening for stdin commands (prepare/play triggered via HA automations)..."

# Every command runs in the background: a briefing plays for 15 min, a journal
# records for 12 and Voxtral synthesises for 50, and none of them may hold back
# the next command. A failed command is logged and the add-on keeps listening.
orchestrate() {
  (cd "${APP_DIR}" && python3 -m src "$@" 2>&1 \
    || echo "Command failed: $*") &
}

# Listen on stdin for commands from HA (hassio.addon_stdin)
# Strip quotes — HA may send "play" instead of play
while read -r CMD; do
  CMD=$(echo "$CMD" | tr -d '"')
  case "$CMD" in
    play:*)
      ENTITIES="${CMD#play:}"
      echo "Received play command for entities: ${ENTITIES}"
      orchestrate play --entities "${ENTITIES}"
      ;;
    check)
      echo "Received check command"
      orchestrate check
      ;;
    radio_record|radio_record:*)
      # "radio_record:eco,sport" fetches the latest episode of those bulletins.
      SOURCES="${CMD#radio_record}"
      SOURCES="${SOURCES#:}"
      echo "Received ${CMD} command"
      orchestrate radio-record --sources "${SOURCES:-franceinfo}"
      ;;
    radio_play:*)
      # radio_play:<entities>[:<bulletins>]
      ARGS="${CMD#radio_play:}"
      ENTITIES="${ARGS%%:*}"
      SOURCES=franceinfo
      case "$ARGS" in *:*) SOURCES="${ARGS#*:}" ;; esac
      echo "Received radio_play command for entities: ${ENTITIES} (${SOURCES})"
      orchestrate radio-play --entities "${ENTITIES}" --sources "${SOURCES}"
      ;;
    prepare|prepare:*)
      # "prepare:<minutes>" bounds the time given to Voxtral.
      BUDGET="${CMD#prepare}"
      BUDGET="${BUDGET#:}"
      echo "Received prepare command"
      orchestrate prepare --budget-minutes "${BUDGET:-75}"
      ;;
    *)
      echo "Unknown command: $CMD (valid: check, play:<entities>, prepare, radio_record[:sources], radio_play:<entities>[:sources])"
      ;;
  esac
done

# Let background commands finish if stdin closes.
wait
