# Journal des versions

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
