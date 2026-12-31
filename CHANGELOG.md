# Journal des versions

## 1.9.0

- Nouvelle voix possible : la synthèse vocale de Gemini (voix « Kore » par défaut), activée par
  l'option `gemini_api_key`, avec Polly en secours. Voxtral n'est alors plus utilisé.

## 1.8.0

- Son du briefing moins étouffé : MP3 en 24 kHz mono, avec un gain constant et un limiteur.
- Les bruits ajoutés par la voix après une pause, en fin de phrase, sont coupés.

## 1.7.2

- Une phrase dont le début est avalé ou déformé est refaite.

## 1.7.1

- Le briefing est envoyé à l'enceinte partie par partie, pour qu'il ne soit plus coupé.

## 1.7.0

- Modèles par défaut : `claude-haiku-5-5`, et `claude-sonnet-5-6` en repli, avec un effort « medium ».
- CLI Claude 2.1.358.
- Une installation existante garde ses réglages : changer `editor_model` et `fallback_model` à la main.
  L'effort « medium » s'applique aussi à un ancien repli `claude-sonnet-5-5`.
- Les nouveaux modèles réfléchissent avant de répondre : la rédaction peut être plus longue.
- Si le modèle refuse la demande par l'API, le modèle de repli est essayé.

## 1.6.0

### À noter avant la mise à jour
- La commande `play` sans enceinte est retirée : utiliser `play:<enceintes>`.
- `latest_briefing_url.txt` n'est plus lu : la première lecture demande un `prepare`.

### Nouveautés
- Commande `check`, capteur `sensor.veille_techno_briefing`, page de configuration en français.
- La clé API Anthropic devient facultative avec l'abonnement Claude.

### Corrections
- La lecture ne bloque plus les autres commandes, et un briefing de la veille n'est plus rejoué.
- Les échecs de lecture et d'enregistrement sont notifiés.
- Sources muettes réparées, sujets déjà traités écartés.
- Temps de synthèse borné, pauses replacées, nettoyage S3 par briefing.
