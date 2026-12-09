"""Optional ntfy push notifications for Sentinel incidents."""

import os
import socket
from typing import Any, Dict
from urllib.parse import quote

import requests


class NtfyNotifier:
    def __init__(self) -> None:
        self.topic = os.getenv("NTFY_TOPIC", "").strip()
        self.server_url = os.getenv("NTFY_SERVER_URL", "https://ntfy.sh").rstrip("/")
        self.token = os.getenv("NTFY_TOKEN", "").strip()
        self.hostname = os.getenv("SENTINEL_HOSTNAME") or socket.gethostname()

    @property
    def enabled(self) -> bool:
        return bool(self.topic)

    def send_incident(self, incident: Dict[str, Any]) -> bool:
        if not self.enabled:
            return False

        severity = str(incident.get("severity", "warning")).lower()
        title = str(incident.get("title", "Sentinel incident"))
        message = "\n".join([
            f"Host: {self.hostname}",
            f"Severity: {severity.upper()}",
            str(incident.get("description") or incident.get("id") or ""),
        ])[:4000]
        headers = {
            "Title": f"[Sentinel {severity.upper()}] {title}"[:250],
            "Priority": "urgent" if severity == "critical" else "high" if severity in {"high", "error"} else "default",
            "Tags": "rotating_light" if severity in {"critical", "high"} else "warning",
        }
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"

        try:
            response = requests.post(
                f"{self.server_url}/{quote(self.topic, safe='')}",
                data=message.encode("utf-8"),
                headers=headers,
                timeout=10,
            )
            response.raise_for_status()
            return True
        except requests.RequestException as exc:
            print(f"[Sentinel ntfy Error] Failed to send {incident.get('id', 'unknown')}: {exc}")
            return False
