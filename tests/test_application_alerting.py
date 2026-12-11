import tempfile
import hashlib
import hmac
import json
import unittest
from pathlib import Path
from unittest.mock import patch

from collectors import application_errors
from collectors import deployment_state
from detectors_application import detect_application_failures
from notification_router import NotificationRouter
from github_webhook import GitHubPushWebhook


class ApplicationLogTests(unittest.TestCase):
    def test_classifies_tracebacks_http_5xx_and_anthropic_failures(self):
        self.assertEqual(application_errors._classify("Traceback (most recent call last):"), "traceback")
        self.assertEqual(application_errors._classify("GET /v1/chat HTTP/1.1 503 Service Unavailable"), "http_5xx")
        self.assertEqual(application_errors._classify("Anthropic API request failed: overloaded"), "provider_api_error")

    def test_old_timestamped_errors_are_outside_window(self):
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=Path(__file__).parent, delete=False
        ) as handle:
            log = Path(handle.name)
            log.write_text(
                "2020-01-01T00:00:00Z ERROR old failure\n"
                "2026-12-09T12:00:00Z ERROR recent failure\n",
                encoding="utf-8",
            )
        try:
            result = application_errors._read_recent_lines(
                log, hours=24,
                now=application_errors.datetime(2026, 12, 9, 13, tzinfo=application_errors.timezone.utc),
            )
        finally:
            log.unlink(missing_ok=True)
        self.assertEqual(len(result), 1)
        self.assertIn("recent", result[0]["message"])

    def test_log_excerpts_redact_tokens_before_exposure(self):
        sanitized = application_errors._redact_sensitive(
            "Authorization: Bearer secret-token api_key=secret-value sk-ant-api03abcdefghijklmnop"
        )
        self.assertNotIn("secret-token", sanitized)
        self.assertNotIn("secret-value", sanitized)
        self.assertNotIn("sk-ant-api03", sanitized)

    def test_generic_errors_need_repetition_but_traceback_is_immediate(self):
        app = {"name": "Test API", "type": "fastapi", "logs": ["app.log"]}
        generic = [{"message": "ERROR: minor issue", "classification": "error", "severity": "medium", "log": "app.log"}]
        with patch.object(application_errors, "APPLICATION_LOGS", [app]), patch.object(
            application_errors, "_read_recent_lines", return_value=generic
        ):
            result = application_errors.collect_application_errors()
        self.assertEqual(result["incidents"], [])

        traceback = [{"message": "Traceback (most recent call last):", "classification": "traceback", "severity": "high", "log": "app.log"}]
        with patch.object(application_errors, "APPLICATION_LOGS", [app]), patch.object(
            application_errors, "_read_recent_lines", return_value=traceback
        ):
            result = application_errors.collect_application_errors()
        self.assertEqual(result["incidents"][0]["severity"], "critical")

    def test_http_5xx_detection_is_critical_and_4xx_is_medium(self):
        health = {"applications": [
            {"name": "api", "type": "fastapi", "url": "http://localhost", "available": True, "status_code": 503},
            {"name": "web", "type": "nextjs", "url": "http://localhost", "available": True, "status_code": 404},
        ]}
        findings = detect_application_failures(health)
        self.assertEqual([item["severity"] for item in findings], ["critical", "medium"])

    def test_latest_deployment_error_is_reported_failed(self):
        result = deployment_state.summarize_latest_run(
            {"name": "MIA Mobile", "webhook_id": "mia-mobile-update"},
            [{"started_at": None, "finished_at": None, "errors": ["EAS API request failed"], "finished": True, "success": False}],
        )
        self.assertEqual(result["status"], "failed")


class NotificationRouterTests(unittest.TestCase):
    def test_push_falls_back_to_email_and_cooldown_deduplicates(self):
        class Fake:
            enabled = True

            def __init__(self, outcomes):
                self.outcomes = outcomes
                self.calls = 0

            def send_incident(self, incident):
                self.calls += 1
                return self.outcomes.pop(0)

        push = Fake([False])
        email = Fake([True])
        now = [1000]
        router = NotificationRouter(push, email, cooldown_seconds=60, clock=lambda: now[0])
        incident = {"id": "app:test:traceback"}
        self.assertTrue(router.send_incident(incident))
        self.assertFalse(router.send_incident(incident))
        self.assertEqual(push.calls, 1)
        self.assertEqual(email.calls, 1)

    def test_email_only_when_push_is_not_configured(self):
        class Fake:
            def __init__(self, enabled):
                self.enabled = enabled
                self.calls = 0

            def send_incident(self, incident):
                self.calls += 1
                return True

        push, email = Fake(False), Fake(False)
        router = NotificationRouter(push, email)
        self.assertTrue(router.send_incident({"id": "one"}))
        self.assertEqual(push.calls, 0)
        self.assertEqual(email.calls, 1)


class GitHubPushWebhookTests(unittest.TestCase):
    def setUp(self):
        self.secret = "test-secret-that-is-not-for-production"
        self.launches = []
        self.handler = GitHubPushWebhook(
            secret=self.secret,
            repository="MAINSUP/sentinel-web",
            branch="master",
            launch_deployment=lambda branch, commit: self.launches.append((branch, commit)),
        )
        self.payload = json.dumps({
            "repository": {"full_name": "MAINSUP/sentinel-web"},
            "ref": "refs/heads/master",
            "after": "a" * 40,
            "deleted": False,
        }).encode()
        self.signature = "sha256=" + hmac.new(
            self.secret.encode(), self.payload, hashlib.sha256
        ).hexdigest()

    def test_valid_push_launches_once_and_duplicate_delivery_is_ignored(self):
        first = self.handler.handle(self.signature, "push", "delivery-1", self.payload)
        duplicate = self.handler.handle(self.signature, "push", "delivery-1", self.payload)
        duplicate_commit = self.handler.handle(self.signature, "push", "delivery-2", self.payload)
        self.assertEqual(first[0], 202)
        self.assertEqual(first[1]["status"], "accepted")
        self.assertEqual(duplicate[1]["status"], "duplicate")
        self.assertEqual(duplicate_commit[1]["status"], "duplicate")
        self.assertEqual(self.launches, [("master", "a" * 40)])

    def test_invalid_signature_and_other_repository_do_not_deploy(self):
        self.assertEqual(
            self.handler.handle("sha256=bad", "push", "delivery-2", self.payload)[0], 401
        )
        other_repo = self.payload.replace(b"MAINSUP/sentinel-web", b"someone/else")
        other_signature = "sha256=" + hmac.new(
            self.secret.encode(), other_repo, hashlib.sha256
        ).hexdigest()
        ignored = self.handler.handle(other_signature, "push", "delivery-3", other_repo)
        self.assertEqual(ignored[1]["status"], "ignored")
        self.assertEqual(self.launches, [])

    def test_non_deployment_branch_and_missing_secret_are_safe(self):
        wrong_branch = self.payload.replace(b"refs/heads/master", b"refs/heads/feature")
        signature = "sha256=" + hmac.new(
            self.secret.encode(), wrong_branch, hashlib.sha256
        ).hexdigest()
        ignored = self.handler.handle(signature, "push", "delivery-4", wrong_branch)
        self.assertEqual(ignored[1]["status"], "ignored")
        disabled = GitHubPushWebhook(secret="").handle(
            self.signature, "push", "delivery-5", self.payload
        )
        self.assertEqual(disabled[0], 503)
        self.assertEqual(self.launches, [])

if __name__ == "__main__":
    unittest.main()
