# Architecture

Le code : `run.sh` lit les commandes et lance `python -m src <commande>`, avec un module par
commande dans `src/commands/`. La vue d'ensemble est dans le [README](../README.md#architecture).

Ce qui survit aux redemarrages est dans `/media/veille-techno` : le manifeste du briefing du
jour, ceux de la radio, les articles deja presentes et l'etat des sources.

## Un matin type

```mermaid
sequenceDiagram
  participant HA as Home Assistant
  participant AO as Add-on
  participant IA as Claude
  participant V as Voxtral et Whisper
  participant S3
  participant E as Echo
  Note over HA,AO: Réveil moins 90 min
  HA->>AO: prepare:75
  AO->>AO: collecte, dédoublonnage, météo
  AO->>IA: articles et météo
  IA-->>AO: segments JSON
  loop chaque phrase
    AO->>V: texte, puis relecture du clip
    V-->>AO: audio vérifié
  end
  AO->>S3: morceaux MP3 de 230 s au plus, noms non devinables
  Note over HA,AO: Le matin, toutes les 30 min
  HA->>AO: radio_record
  AO->>S3: journal découpé aux pauses
  Note over HA,E: Heure du réveil
  HA->>AO: play:enceinte
  AO->>HA: notify.alexa_media, un appel par morceau
  HA->>E: lecture
  E->>S3: télécharge le MP3
  AO-->>HA: veille_techno_play_done
  Note over HA,E: Lever
  HA->>AO: radio_play:enceinte:franceinfo,eco,sport
  AO->>HA: morceaux, l'un après l'autre
  AO-->>HA: radio_journal_done
```

## Replis du briefing

```mermaid
flowchart TD
  A["prepare"] --> B{"Au moins 5 articles ?"}
  B -->|non| N["Notification d'échec"]
  B -->|oui| C{"CLI Claude disponible ?"}
  C -->|oui| E{"Voxtral dans le budget ?"}
  C -->|non| D{"API Anthropic disponible ?"}
  D -->|oui| E
  D -->|non| N
  E -->|oui| G["Découpe et envoi sur S3"]
  E -->|non| F{"Polly disponible ?"}
  F -->|oui| G
  F -->|non| N
  G --> H["URL du jour enregistrées"]
  N --> I["play annonce : pas de briefing ce matin"]
```

## Serveurs de voix

L'add-on attend deux serveurs HTTP sur la meme machine, joignables depuis le Pi :

- **Synthese (Voxtral)**, a l'adresse `voxtral_url` : `POST /v1/audio/speech` avec
  `{"input": ..., "voice": ..., "response_format": "wav"}`, qui repond un WAV PCM 16 bits.
- **Controle (Whisper)**, port 8809 : `POST /inference` (fichier `file`,
  `response_format=json`), qui repond `segments[].tokens[]` avec `text`, `t0` et `t1` en
  millisecondes.

Sans le second, le briefing continue sans controle. Sans le premier, Polly prend le relais.
