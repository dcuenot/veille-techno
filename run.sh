#!/bin/bash
set -e

echo "=== Veille Techno add-on starting ==="

# Overridable so the tests can run this script outside the container.
OPTIONS_FILE="${OPTIONS_FILE:-/data/options.json}"
APP_DIR="${APP_DIR:-/app}"
MEDIA_DIR="${MEDIA_DIR:-/media/veille-techno}"

# Read options via jq
ANTHROPIC_API_KEY=$(jq -r '.anthropic_api_key' "$OPTIONS_FILE")
AWS_ACCESS_KEY_ID=$(jq -r '.aws_access_key_id' "$OPTIONS_FILE")
AWS_SECRET_ACCESS_KEY=$(jq -r '.aws_secret_access_key' "$OPTIONS_FILE")
AWS_DEFAULT_REGION=$(jq -r '.aws_default_region' "$OPTIONS_FILE")
OWM_API_KEY=$(jq -r '.owm_api_key' "$OPTIONS_FILE")
CLAUDE_CODE_OAUTH_TOKEN=$(jq -r '.claude_oauth_token // ""' "$OPTIONS_FILE")
export ANTHROPIC_API_KEY
export CLAUDE_CODE_OAUTH_TOKEN
export AWS_ACCESS_KEY_ID
export AWS_SECRET_ACCESS_KEY
export AWS_DEFAULT_REGION
export OWM_API_KEY

# HA API access via Supervisor (auto-injected)
export HA_URL="http://supervisor/core"
export HA_TOKEN="${SUPERVISOR_TOKEN}"

# Generate settings.yaml from add-on options
POLLY_VOICE=$(jq -r '.polly_voice' "$OPTIONS_FILE")
VOXTRAL_URL=$(jq -r '.voxtral_url // ""' "$OPTIONS_FILE")
WEATHER_CITY=$(jq -r '.weather_city' "$OPTIONS_FILE")
WEATHER_LAT=$(jq -r '.weather_lat' "$OPTIONS_FILE")
WEATHER_LON=$(jq -r '.weather_lon' "$OPTIONS_FILE")
S3_BUCKET=$(jq -r '.s3_bucket // ""' "$OPTIONS_FILE")
EDITOR_MODEL=$(jq -r '.editor_model' "$OPTIONS_FILE")
FALLBACK_MODEL=$(jq -r '.fallback_model // "claude-sonnet-5-5"' "$OPTIONS_FILE")
MAX_GENERAL=$(jq -r '.max_general_news' "$OPTIONS_FILE")
MAX_TECH=$(jq -r '.max_tech_news' "$OPTIONS_FILE")
LOG_LEVEL=$(jq -r '.log_level' "$OPTIONS_FILE")

mkdir -p "${APP_DIR}/config" "${APP_DIR}/output" "${APP_DIR}/logs" "${MEDIA_DIR}"

cat > "${APP_DIR}/config/settings.yaml" << YAML
timezone: "Europe/Paris"

weather:
  city: "${WEATHER_CITY}"
  lat: ${WEATHER_LAT}
  lon: ${WEATHER_LON}

editor:
  model: "${EDITOR_MODEL}"
  fallback_model: "${FALLBACK_MODEL}"
  max_general_news: ${MAX_GENERAL}
  max_tech_news: ${MAX_TECH}

audio:
  engine: "polly"
  voice: "${POLLY_VOICE}"
  voxtral_url: "${VOXTRAL_URL}"
  voxtral_voice: "fr_female"
  output_dir: "${APP_DIR}/output"
  retention_days: 7

publisher:
  ha_media_dir: "${MEDIA_DIR}"
  s3_bucket: "${S3_BUCKET}"

logging:
  level: "${LOG_LEVEL}"
  log_dir: "${APP_DIR}/logs"

sources:
  - name: "Le Monde"
    type: "rss"
    category: "general"
    url: "https://www.lemonde.fr/rss/une.xml"
  - name: "France Info"
    type: "rss"
    category: "general"
    url: "https://www.francetvinfo.fr/titres.rss"
  - name: "Maddyness"
    type: "rss"
    category: "tech"
    url: "https://www.maddyness.com/feed/"
  - name: "Le Monde Pixels"
    type: "rss"
    category: "tech"
    url: "https://www.lemonde.fr/pixels/rss_full.xml"
  - name: "Le Monde Economie"
    type: "rss"
    category: "general"
    url: "https://www.lemonde.fr/economie/rss_full.xml"
  - name: "La Tribune"
    type: "rss"
    category: "general"
    url: "https://www.latribune.fr/feed.xml"
  - name: "BBC News"
    type: "rss"
    category: "general"
    url: "https://feeds.bbci.co.uk/news/technology/rss.xml"
  - name: "Hacker News"
    type: "hackernews"
    category: "tech"
    url: ""
  - name: "TechCrunch"
    type: "rss"
    category: "tech"
    url: "https://techcrunch.com/feed/"
  - name: "GitHub Trending"
    type: "github_trending"
    category: "tech"
    url: ""
  - name: "dev.to"
    type: "rss"
    category: "tech"
    url: "https://dev.to/feed"
  - name: "Anthropic Blog"
    type: "rss"
    category: "tech"
    url: "https://raw.githubusercontent.com/taobojlen/anthropic-rss-feed/main/anthropic_news_rss.xml"
  - name: "OpenAI Blog"
    type: "rss"
    category: "tech"
    url: "https://openai.com/blog/rss.xml"
  - name: "Google AI Blog"
    type: "rss"
    category: "tech"
    url: "https://blog.google/technology/ai/rss/"
  - name: "AWS What's New"
    type: "rss"
    category: "tech"
    url: "https://aws.amazon.com/about-aws/whats-new/recent/feed/"
  - name: "Google Cloud Blog"
    type: "rss"
    category: "tech"
    url: "https://cloudblog.withgoogle.com/rss"
  - name: "The Hacker News Security"
    type: "rss"
    category: "tech"
    url: "https://feeds.feedburner.com/TheHackersNews"
  - name: "NowTech TV"
    type: "rss"
    category: "tech"
    url: "https://flipboard.com/@jkeinborg/nowtechtv-ogcbmgbby.rss"
  - name: "Korben"
    type: "rss"
    category: "tech"
    url: "https://korben.info/feed"
  - name: "Boris Cherny (Bluesky)"
    type: "rss"
    category: "tech"
    url: "https://bsky.app/profile/bcherny.bsky.social/rss"
  - name: "Arnaud Heritier (Bluesky)"
    type: "rss"
    category: "tech"
    url: "https://bsky.app/profile/aheritier.net/rss"
YAML

echo "Configuration generated"
echo "Listening for stdin commands (prepare/play triggered via HA automations)..."

# Listen on stdin for commands from HA (hassio.addon_stdin)
# Strip quotes — HA may send "play" instead of play
while read -r CMD; do
  CMD=$(echo "$CMD" | tr -d '"')
  case "$CMD" in
    play:*)
      ENTITIES="${CMD#play:}"
      echo "Received play command for entities: ${ENTITIES}"
      cd "${APP_DIR}" && python3 -m src.orchestrator --play --entities "${ENTITIES}" --config config/settings.yaml 2>&1
      ;;
    play)
      echo "Received play command"
      cd "${APP_DIR}" && python3 -m src.orchestrator --play --config config/settings.yaml 2>&1
      ;;
    radio_record|radio_record:*)
      # En arriere-plan : l'enregistrement dure 5 a 12 min et ne doit pas
      # bloquer la lecture du journal precedent. "radio_record:eco,sport"
      # recupere le dernier episode de ces rubriques.
      SOURCES="${CMD#radio_record}"
      SOURCES="${SOURCES#:}"
      echo "Received ${CMD} command"
      (cd "${APP_DIR}" && python3 -m src.orchestrator --radio-record --sources "${SOURCES:-franceinfo}" --config config/settings.yaml 2>&1) &
      ;;
    radio_play:*)
      # radio_play:<enceintes>[:<rubriques>]
      ARGS="${CMD#radio_play:}"
      ENTITIES="${ARGS%%:*}"
      SOURCES=franceinfo
      case "$ARGS" in *:*) SOURCES="${ARGS#*:}" ;; esac
      echo "Received radio_play command for entities: ${ENTITIES} (${SOURCES})"
      (cd "${APP_DIR}" && python3 -m src.orchestrator --radio-play --entities "${ENTITIES}" --sources "${SOURCES}" --config config/settings.yaml 2>&1) &
      ;;
    prepare|prepare:*)
      # En arriere-plan : la synthese Voxtral prend 35 a 50 min et ne doit pas
      # bloquer les autres commandes. "prepare:<minutes>" borne le temps alloue.
      BUDGET="${CMD#prepare}"
      BUDGET="${BUDGET#:}"
      echo "Received prepare command"
      (cd "${APP_DIR}" && python3 -m src.orchestrator --prepare --budget-minutes "${BUDGET:-75}" --config config/settings.yaml 2>&1) &
      ;;
    *)
      echo "Unknown command: $CMD (valid: play, prepare, radio_record[:sources], radio_play:<entities>[:sources])"
      ;;
  esac
done

# Let background commands finish if stdin closes.
wait
