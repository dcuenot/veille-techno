# Architecture

Le code : `run.sh` lit les commandes et lance `python -m src <commande>`, dont le code est dans
`src/commands/`. La vue d'ensemble est dans le [README](../README.md#architecture).

Ce qui survit aux redemarrages est dans `/media/veille-techno` : le manifeste du briefing du
jour, ceux de la radio, les articles deja presentes et l'etat des sources.

## Un matin type

```mermaid
sequenceDiagram
  participant HA as Home Assistant
  participant AO as Add-on
  participant IA as Claude
  participant V as Voxtral et Whisper (ou API Gemini)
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
  C -->|oui| E{"Voix Gemini ou Voxtral dans le budget ?"}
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
  `{"input": ..., "voice": ..., "response_format": "wav"}`, qui repond un WAV PCM 16 bits
  mono.
- **Controle (Whisper)**, port 8809 : `POST /inference` (fichier `file`,
  `response_format=json`), qui repond `segments[].tokens[]` avec `text`, `t0` et `t1` en
  millisecondes.

Sans le second, le briefing continue sans controle. Sans le premier, Polly prend le relais.

### Installation

Exemple qui tourne sur un VPS Debian 12 x86_64 (4 vCPU avec AVX2, 8 Go de RAM, sans GPU).
Les deux serveurs sont le meme programme, [CrispASR](https://github.com/CrispStrobe/CrispASR),
ici la version [v0.8.57](https://github.com/CrispStrobe/CrispASR/releases/tag/v0.8.57) deja
compilee (`crispasr-linux-x86_64.tar.gz`). Compter 2,5 Go de RAM pour la synthese et environ
3 fois la duree de l'audio pour le produire.

Ces serveurs n'ont aucune authentification : ne les faire ecouter que sur une adresse privee,
par exemple celle d'un reseau Tailscale partage avec le Pi. Dans la suite, `<ADRESSE_PRIVEE>`
est cette adresse.

1. Decompresser l'archive dans `~/tts/bin/`, ce qui donne `~/tts/bin/crispasr-linux-x86_64/`.
2. Telecharger les modeles dans `~/tts/` :
   - [voxtral-4b-tts-q4_k.gguf](https://huggingface.co/cstr/voxtral-4b-tts-GGUF) (2,4 Go),
     sous licence CC BY-NC 4.0, donc sans usage commercial ;
   - [ggml-large-v3-turbo-q5_0.bin](https://huggingface.co/ggerganov/whisper.cpp) (575 Mo).

   Au premier demarrage de la synthese, CrispASR telecharge aussi un petit modele de
   ponctuation dans `~/.cache/crispasr`.
3. Creer `~/.config/systemd/user/voxtral-tts.service` :

   ```ini
   [Unit]
   Description=Voxtral TTS server
   StartLimitIntervalSec=0

   [Service]
   WorkingDirectory=%h/tts
   Environment=LD_LIBRARY_PATH=%h/tts/bin/crispasr-linux-x86_64
   ExecStart=%h/tts/bin/crispasr-linux-x86_64/crispasr --server --backend voxtral-tts -m %h/tts/voxtral-4b-tts-q4_k.gguf -t 4 --voice fr_female --speaker-identity synthetic --host <ADRESSE_PRIVEE> --port 8808
   Restart=always
   RestartSec=15
   Nice=10
   MemoryMax=5G

   [Install]
   WantedBy=default.target
   ```

4. Creer `voxtral-asr.service` sur le meme modele, avec `Description=Whisper checker`,
   `MemoryMax=2500M` et :

   ```ini
   ExecStart=%h/tts/bin/crispasr-linux-x86_64/crispasr --server --backend whisper -m %h/tts/ggml-large-v3-turbo-q5_0.bin -l fr -t 4 --host <ADRESSE_PRIVEE> --port 8809
   ```

5. Si l'adresse est celle de Tailscale, elle arrive quelques secondes apres le demarrage de la
   machine, et le serveur lance trop tot s'arrete sans erreur. L'attendre, dans chacun des deux
   services, sous `[Service]` :

   ```ini
   ExecStartPre=/bin/sh -c 'until ip -4 addr show tailscale0 | grep -qwF <ADRESSE_PRIVEE>; do sleep 2; done'
   TimeoutStartSec=300
   ```

6. Demarrer les services, et les garder actifs sans session ouverte :

   ```sh
   sudo loginctl enable-linger "$USER"
   systemctl --user daemon-reload
   systemctl --user enable --now voxtral-tts voxtral-asr
   ```

7. Verifier que `curl http://<ADRESSE_PRIVEE>:8808/health` et le meme appel sur le port 8809
   repondent `"status":"ok"`, mettre `http://<ADRESSE_PRIVEE>:8808` dans l'option `voxtral_url`,
   puis envoyer la commande `check` a l'add-on.

