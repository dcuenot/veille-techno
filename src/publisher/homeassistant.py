from __future__ import annotations

import logging

import requests

logger = logging.getLogger(__name__)


class HomeAssistantPublisher:
    """Playback, events and notifications through the Home Assistant API."""

    def __init__(self, ha_url: str, ha_token: str, media_player_entities: tuple[str, ...] = ()) -> None:
        self.ha_url = ha_url.rstrip("/")
        self.ha_token = ha_token
        self.media_player_entities = media_player_entities

    def play_tts(self, text: str) -> bool:
        """Send briefing text via notify.alexa_media TTS to all entities simultaneously."""
        url = f"{self.ha_url}/api/services/notify/alexa_media"
        targets = list(self.media_player_entities)
        try:
            response = requests.post(
                url,
                headers={
                    "Authorization": f"Bearer {self.ha_token}",
                    "Content-Type": "application/json",
                },
                json={
                    "message": text,
                    "target": targets,
                    "data": {"type": "tts"},
                },
                timeout=300,
            )
            response.raise_for_status()
            logger.info("TTS triggered on %s (%d chars)", targets, len(text))
            return True
        except requests.exceptions.HTTPError:
            logger.error("TTS failed on %s: HTTP %s", targets, response.status_code)
        except requests.exceptions.RequestException:
            logger.error("TTS failed on %s: connection error", targets, exc_info=True)
        return False

    def fire_event(self, event_type: str, event_data: dict | None = None) -> None:
        """Fire a custom event on HA event bus."""
        url = f"{self.ha_url}/api/events/{event_type}"
        try:
            response = requests.post(
                url,
                headers={
                    "Authorization": f"Bearer {self.ha_token}",
                    "Content-Type": "application/json",
                },
                json=event_data or {},
                timeout=10,
            )
            response.raise_for_status()
            logger.info("Event %s fired", event_type)
        except Exception:
            logger.error("Failed to fire event %s", event_type, exc_info=True)

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.ha_token}", "Content-Type": "application/json"}

    def reachable(self) -> None:
        """Raise unless the Home Assistant API accepts the token."""
        requests.get(f"{self.ha_url}/api/", headers=self._headers(), timeout=10).raise_for_status()

    def set_state(self, entity_id: str, state: str, attributes: dict) -> None:
        """Publish a sensor. Home Assistant forgets it when it restarts."""
        try:
            requests.post(
                f"{self.ha_url}/api/states/{entity_id}", headers=self._headers(),
                json={"state": state, "attributes": attributes}, timeout=10,
            ).raise_for_status()
        except requests.exceptions.RequestException:
            logger.error("Failed to publish %s", entity_id, exc_info=True)

    def notify(self, title: str, message: str) -> None:
        """Send a persistent notification via HA API."""
        try:
            requests.post(
                f"{self.ha_url}/api/services/notify/persistent_notification", headers=self._headers(),
                json={"title": title, "message": message}, timeout=10,
            ).raise_for_status()
            logger.info("Notification sent to HA")
        except Exception:
            logger.error("Failed to send notification to HA")

    def notify_failure(self, message: str) -> None:
        self.notify("Veille Techno - Erreur", message)
