"""Select push delivery when configured, retaining Resend email as fallback."""

import time
from typing import Any, Dict


class NotificationRouter:
    def __init__(self, push_notifier, email_notifier, cooldown_seconds=900, clock=time.time):
        self.push_notifier = push_notifier
        self.email_notifier = email_notifier
        self.cooldown_seconds = cooldown_seconds
        self.clock = clock
        self.last_sent = {}

    def send_incident(self, incident: Dict[str, Any]) -> bool:
        incident_id = str(incident.get("id", "unknown"))
        now = self.clock()
        if now - self.last_sent.get(incident_id, float("-inf")) < self.cooldown_seconds:
            return False

        if self.push_notifier.enabled:
            sent = self.push_notifier.send_incident(incident)
            if not sent:
                sent = self.email_notifier.send_incident(incident)
        else:
            sent = self.email_notifier.send_incident(incident)

        if sent:
            self.last_sent[incident_id] = now
        return sent
