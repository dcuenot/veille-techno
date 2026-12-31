# Veille Techno

Un briefing audio chaque matin sur les enceintes Echo, et les journaux de franceinfo.

## Premier réglage

1. Onglet **Configuration** : renseigner au moins un accès Claude (token d'abonnement ou clé
   API), les clés AWS, la clé OpenWeatherMap et le bucket S3.
2. Démarrer l'add-on.
3. Envoyer la commande `check` (Outils de développement > Actions > `hassio.addon_stdin`).
   Une notification donne le résultat de chaque service.

```yaml
action: hassio.addon_stdin
data:
  addon: local_veille_techno
  input: check
```

## Voix

La première voix configurée lit le briefing, et Polly prend le relais si elle échoue :

1. **Gemini**, si `gemini_api_key` est renseignée (clé créée dans Google AI Studio). Le texte du
   briefing, ville de la météo comprise, est envoyé à Google.
2. **Voxtral**, si `voxtral_url` est renseignée.
3. **Polly** sinon.

## Commandes

| Commande | Effet |
|----------|-------|
| `check` | Teste chaque service |
| `prepare` ou `prepare:<minutes>` | Prépare le briefing du jour |
| `play:<enceintes>` | Lit le briefing du jour |
| `radio_record` ou `radio_record:eco,sport` | Enregistre les bulletins |
| `radio_play:<enceinte>[:<rubriques>]` | Lit les bulletins du jour |

## Suivi

- `sensor.veille_techno_briefing` : heure du dernier briefing, durée, voix utilisée et
  sources sans article. Il disparaît au redémarrage de Home Assistant et revient au briefing
  suivant.
- Les échecs arrivent en notification persistante.
