# Veille Techno

Briefing matinal audio automatise — collecte de news, editorialisation par IA, synthese vocale, diffusion sur Amazon Echo via Home Assistant.

## Architecture

```mermaid
flowchart LR
  subgraph ext["Sources externes"]
    RSS["Flux RSS, Hacker News, GitHub Trending"]
    OWM["OpenWeatherMap"]
    RF["Radio France : direct et podcasts"]
  end
  subgraph pi["Raspberry Pi, Home Assistant"]
    HA["Automatisations"]
    subgraph addon["Add-on veille-techno"]
      RUN["run.sh : commandes stdin"]
      BRIEF["Briefing : collecte, tri, rédaction, voix"]
      RADIO["Radio : enregistrement et découpe"]
      MEDIA[("/media/veille-techno : URL et manifestes")]
    end
    AMP["Alexa Media Player"]
  end
  subgraph vps["VPS, réseau privé"]
    VOX["Voxtral"]
    WHI["Whisper"]
  end
  CLAUDE["Claude : CLI, puis API en secours"]
  GEMINI["API Gemini : voix, facultative"]
  POLLY["Amazon Polly, en secours"]
  S3[("S3")]
  ECHO["Enceintes Echo"]

  HA -->|"prepare, play, radio_*"| RUN
  RUN --> BRIEF
  RUN --> RADIO
  RSS --> BRIEF
  OWM --> BRIEF
  RF --> RADIO
  BRIEF --> CLAUDE
  BRIEF --> VOX
  BRIEF --> GEMINI
  BRIEF --> WHI
  BRIEF -.-> POLLY
  BRIEF --> S3
  RADIO --> S3
  BRIEF --> MEDIA
  RADIO --> MEDIA
  RUN -->|"lecture"| AMP
  AMP --> ECHO
  S3 -->|"MP3"| ECHO
  RUN -->|"évènements de fin, capteur, notifications"| HA
```

Details dans [docs/architecture.md](docs/architecture.md).

## Installation (Add-on Home Assistant)

### Prerequis

- Home Assistant OS sur Raspberry Pi (ou autre)
- Alexa Media Player installe via HACS
- Un acces Claude (abonnement ou cle API Anthropic), des cles AWS (Polly + S3) et OpenWeatherMap

### Installation

1. Depuis le terminal SSH de HA :

```bash
cd /addons
git clone https://github.com/dcuenot/veille-techno veille_techno
```

2. Dans HA : **Settings > Add-ons > Recharger** (bouton en haut a droite)
3. L'add-on "Veille Techno" apparait dans **Add-ons locaux**
4. Cliquer > **Installer**
5. Onglet **Configuration** : remplir les cles API et parametres
6. **Demarrer** l'add-on

### Configuration

| Parametre | Description |
|-----------|-------------|
| `anthropic_api_key` | Cle API Anthropic (console.anthropic.com), secours si la CLI echoue |
| `claude_oauth_token` | Optionnel : token `claude setup-token` ; le briefing passe alors par la souscription Claude (CLI `claude -p`), avec repli sur la cle API |
| `aws_access_key_id` | Cle d'un utilisateur IAM limite a la policy [ci-dessous](#droits-aws) |
| `aws_secret_access_key` | Secret AWS |
| `owm_api_key` | Cle OpenWeatherMap (gratuit) |
| `weather_city` / `weather_lat` / `weather_lon` | Localisation meteo |
| `s3_bucket` | Bucket S3 pour heberger les MP3 |
| `polly_voice` | Voix Polly (defaut: Lea), secours si Gemini ou Voxtral ne repond pas |
| `gemini_api_key` | Cle API Gemini, facultative. Renseignee, Gemini lit le briefing (Polly en secours) et `voxtral_url` est ignore |
| `gemini_voice`, `gemini_model` | Voix (defaut: Kore) et modele (defaut: `gemini-3.8-flash-lite-tts`) |
| `voxtral_url` | Serveur Voxtral auto-heberge (ex. `http://100.x.y.z:8808`), vide = Polly. Un serveur Whisper (port 8809) relit chaque phrase, voir [les serveurs de voix](docs/architecture.md#serveurs-de-voix) |
| `editor_model` | Modele Claude (defaut: claude-haiku-5-5) |
| `fallback_model` | Modele du repli API quand la CLI echoue (defaut: claude-sonnet-5-6) |
| `max_general_news` / `max_tech_news` | Nombre de news par categorie |

### Droits AWS

Policy IAM minimale (remplacer `MON_BUCKET`) :

```json
{
  "Version": "2012-10-17",
  "Statement": [
    { "Effect": "Allow", "Action": "polly:SynthesizeSpeech", "Resource": "*" },
    {
      "Effect": "Allow",
      "Action": ["s3:PutObject", "s3:DeleteObject"],
      "Resource": "arn:aws:s3:::MON_BUCKET/veille-techno/*"
    },
    {
      "Effect": "Allow",
      "Action": "s3:ListBucket",
      "Resource": "arn:aws:s3:::MON_BUCKET",
      "Condition": { "StringLike": { "s3:prefix": "veille-techno/*" } }
    },
    { "Effect": "Allow", "Action": "s3:GetBucketLocation", "Resource": "arn:aws:s3:::MON_BUCKET" }
  ]
}
```

### Stockage S3

Alexa telecharge les MP3 sans authentification. Sur le bucket :

1. Dans **Autorisations > Bloquer l'acces public**, decocher les deux reglages lies aux
   *politiques* de bucket.
2. Ajouter la policy suivante, qui autorise la lecture des objets sans autoriser le listage :

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Effect": "Allow",
      "Principal": "*",
      "Action": "s3:GetObject",
      "Resource": "arn:aws:s3:::MON_BUCKET/veille-techno/*"
    }
  ]
}
```

La commande `check` verifie que la lecture anonyme fonctionne.

### Commandes stdin

L'add-on ecoute les commandes via `hassio.addon_stdin` :

| Commande | Description |
|----------|-------------|
| `prepare` | Collecte les news, genere le briefing audio, upload sur S3 |
| `prepare:<minutes>` | Idem, avec le temps maximal laisse a Voxtral avant secours Polly |
| `check` | Teste chaque service et affiche le resultat dans une notification |
| `play:entity1,entity2` | Joue le briefing du jour sur ces enceintes |
| `radio_record` | Enregistre le journal franceinfo qui commence |
| `radio_record:eco,sport` | Recupere le dernier flash eco (du jour) et franceinfo sports (week-end, moins de 24 h) |
| `radio_play:<entite>` | Joue le dernier journal franceinfo du jour |
| `radio_play:<entite>:franceinfo,eco,sport` | Enchaine les rubriques dans cet ordre, puis un seul evenement `radio_journal_done` |

### Automatisations HA

#### Prerequis : helpers HA

Creer deux helpers dans **Parametres > Appareils & services > Helpers** :

- `input_datetime.iphone_alarm_datetime` (heure uniquement, pas de date)
- `input_boolean.iphone_alarm_turn_on`

Ces helpers peuvent etre mis a jour via un Raccourci iOS qui envoie l'heure d'alarme a HA.

#### 1. Prepare (90 min avant le reveil)

Voxtral met 35 a 55 min : `prepare:75` lui laisse 75 min avant de passer a Polly. Avec Gemini, quelques
minutes suffisent.

```yaml
alias: "Veille Techno - Prepare"
trigger:
  - platform: template
    value_template: >
      {% set alarm = states('input_datetime.iphone_alarm_datetime').split(':') %}
      {% set alarm_min = alarm[0]|int * 60 + alarm[1]|int %}
      {% set now_min = now().hour * 60 + now().minute %}
      {{ now_min == alarm_min - 90 }}
condition:
  - condition: state
    entity_id: input_boolean.iphone_alarm_turn_on
    state: "on"
action:
  - service: hassio.addon_stdin
    data:
      addon: local_veille_techno
      input: prepare:75
```

#### 2. Play (a l'heure du reveil)

```yaml
alias: "Veille Techno - Play"
trigger:
  - platform: time
    at: input_datetime.iphone_alarm_datetime
condition:
  - condition: state
    entity_id: input_boolean.iphone_alarm_turn_on
    state: "on"
action:
  - service: media_player.volume_set
    target:
      entity_id:
        - media_player.echo_1
        - media_player.echo_2
    data:
      volume_level: 0.5
  - service: hassio.addon_stdin
    data:
      addon: local_veille_techno
      input: "play:media_player.echo_1,media_player.echo_2"
```

#### 3. Spotify apres le briefing

L'evenement `veille_techno_play_done` part aussi quand rien n'a pu etre joue (`ok: false`) :
pas de briefing du jour (l'enceinte l'annonce) ou lecture refusee. Une notification
Home Assistant donne alors la raison.

```yaml
alias: "Veille Techno - Spotify"
trigger:
  - platform: event
    event_type: veille_techno_play_done
action:
  - service: media_player.volume_set
    target:
      entity_id:
        - media_player.echo_1
        - media_player.echo_2
    data:
      volume_level: 0.3
  - service: media_player.play_media
    target:
      entity_id: media_player.echo_1
    data:
      media_content_id: "Mes favoris sur Spotify"
      media_content_type: custom
```

#### 4. Radio

Le journal de franceinfo s'enregistre au moment ou il commence (60 s de tolerance) ; les
flashs eco et sport se telechargent une fois publies. La lecture ne doit pas tomber pendant
le briefing sur la meme enceinte : les deux se chevaucheraient.

```yaml
alias: "Veille Techno - Radio, enregistrement"
trigger:
  - platform: time_pattern
    minutes: 29
    seconds: 50
  - platform: time_pattern
    minutes: 59
    seconds: 50
condition:
  - condition: time
    after: "05:15:00"
    before: "09:00:00"
action:
  - service: hassio.addon_stdin
    data:
      addon: local_veille_techno
      input: radio_record
```

```yaml
alias: "Veille Techno - Radio, lecture"
trigger:
  - platform: state
    entity_id: binary_sensor.salle_de_bain_occupee  # a adapter
    to: "on"
condition:
  - condition: time
    after: "06:00:00"
    before: "10:00:00"
  # une seule lecture par jour
  - condition: template
    value_template: >
      {{ this.attributes.last_triggered is none
         or this.attributes.last_triggered.date() < now().date() }}
action:
  - service: hassio.addon_stdin
    data:
      addon: local_veille_techno
      input: radio_record:eco,sport
  - delay: "00:01:00"
  - service: hassio.addon_stdin
    data:
      addon: local_veille_techno
      input: "radio_play:media_player.echo_2:franceinfo,eco,sport"
mode: single
```

## Developpement local

### Setup

Python 3.12 (version de l'image et de l'integration continue) et ffmpeg.

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
cp .env.example .env
cp config/options.example.json config/options.json
```

### Tests

```bash
source .venv/bin/activate
python -m pytest --cov=src --cov-report=term-missing -v
```

### Verification des services

```bash
set -a; . ./.env; set +a
python -m src --options config/options.json check
```

## Cout estime

Avec Voxtral et l'abonnement Claude, il reste, en plus du serveur de voix et de l'abonnement,
le stockage S3 et les secours, soit moins de 1 EUR par mois. Sans eux : environ 16 USD par million de caracteres pour Polly (voix
neuronale) et l'API Claude au tarif du modele choisi.

La voix Gemini a une offre gratuite limitee en nombre de requetes, puis se paie au volume (voir les
[tarifs de l'API Gemini](https://ai.google.dev/gemini-api/docs/pricing)).

## Licence

[MIT](LICENSE)
