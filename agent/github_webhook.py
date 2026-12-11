"""Authenticated GitHub push hook for the Sentinel Web deployment."""

import hashlib
import hmac
import json
import re
from collections import OrderedDict
from typing import Callable, Dict, Optional, Tuple


class GitHubPushWebhook:
    """Validate signed GitHub deliveries and schedule only allowed pushes."""

    def __init__(
        self,
        secret: str,
        repository: str = "MAINSUP/sentinel-web",
        branch: str = "master",
        launch_deployment: Optional[Callable[[str, str], None]] = None,
        max_seen_deliveries: int = 1000,
    ) -> None:
        self.secret = secret
        self.repository = repository
        self.branch = branch
        self.launch_deployment = launch_deployment
        self.max_seen_deliveries = max_seen_deliveries
        self.seen_deliveries = OrderedDict()
        self.seen_commits = OrderedDict()

    def handle(
        self,
        signature: str,
        event: str,
        delivery_id: str,
        body: bytes,
    ) -> Tuple[int, Dict[str, str]]:
        if not self.secret:
            return 503, {"status": "unconfigured", "detail": "GitHub webhook secret is not configured"}

        expected = "sha256=" + hmac.new(
            self.secret.encode("utf-8"), body, hashlib.sha256
        ).hexdigest()
        if not signature or not hmac.compare_digest(expected, signature):
            return 401, {"status": "unauthorized"}

        if not delivery_id:
            return 400, {"status": "invalid", "detail": "Missing GitHub delivery ID"}

        if delivery_id in self.seen_deliveries:
            return 202, {"status": "duplicate", "delivery_id": delivery_id}

        if event != "push":
            self._remember(delivery_id)
            return 202, {"status": "ignored", "reason": "event is not push"}

        try:
            payload = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return 400, {"status": "invalid", "detail": "Invalid JSON payload"}
        if not isinstance(payload, dict):
            return 400, {"status": "invalid", "detail": "Expected a JSON object"}

        repository_data = payload.get("repository")
        if not isinstance(repository_data, dict):
            return 400, {"status": "invalid", "detail": "Missing repository metadata"}
        repository = repository_data.get("full_name")
        if repository != self.repository:
            self._remember(delivery_id)
            return 202, {"status": "ignored", "reason": "repository is not configured"}

        expected_ref = f"refs/heads/{self.branch}"
        if payload.get("ref") != expected_ref or payload.get("deleted") is True:
            self._remember(delivery_id)
            return 202, {"status": "ignored", "reason": "push is not for the deployment branch"}

        commit = str(payload.get("after") or "")
        if not re.fullmatch(r"[0-9a-fA-F]{40}", commit):
            return 400, {"status": "invalid", "detail": "Missing or invalid pushed commit"}

        if self.launch_deployment is None:
            return 503, {"status": "unavailable", "detail": "Deployment launcher is not configured"}

        commit_key = f"{repository}:{expected_ref}:{commit.lower()}"
        if commit_key in self.seen_commits:
            self._remember(delivery_id)
            return 202, {"status": "duplicate", "commit": commit}

        try:
            self.launch_deployment(self.branch, commit)
        except Exception:
            return 503, {"status": "unavailable", "detail": "Unable to start deployment"}

        self._remember(delivery_id)
        self.seen_commits[commit_key] = None
        while len(self.seen_commits) > self.max_seen_deliveries:
            self.seen_commits.popitem(last=False)
        return 202, {
            "status": "accepted",
            "repository": self.repository,
            "branch": self.branch,
            "commit": commit,
            "delivery_id": delivery_id,
        }

    def _remember(self, delivery_id: str) -> None:
        self.seen_deliveries[delivery_id] = None
        while len(self.seen_deliveries) > self.max_seen_deliveries:
            self.seen_deliveries.popitem(last=False)
