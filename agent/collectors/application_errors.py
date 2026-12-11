import re
from pathlib import Path
from datetime import datetime, timezone, timedelta


APPLICATION_LOGS = [
    {
        "name": "MIA Web",
        "type": "nextjs",
        "logs": [
            "/home/mainsup/projects/MIA/mia-web/webhook.log",
            "/home/mainsup/projects/MIA/mia-web/mia-web.log",
        ],
    },
    {
        "name": "MIA API",
        "type": "fastapi",
        "logs": [
            "/home/mainsup/projects/MIA/mia-api/api.log",
            "/home/mainsup/projects/MIA/mia-api/app.log",
        ],
    },
    {
        "name": "GitHub Webhook",
        "type": "webhook",
        "logs": [
            "/home/mainsup/projects/MIA/webhook.log",
            "/home/mainsup/projects/SEAVIE/webhook.log",
        ],
    },
]


ERROR_PATTERNS = [
    (re.compile(r"(?:http(?:/\d(?:\.\d)?)?\s*|status(?:_code)?\s*[=: ]\s*)50[0-4]\b", re.I), "http_5xx"),
    (re.compile(r"\b(?:anthropic|claude|openai)\b.*\b(?:api|request|error|failed|failure|timeout|overloaded|rate.?limit)\b|\b(?:api|request)\b.*\b(?:anthropic|claude|openai)\b.*\b(?:error|failed|failure|timeout|overloaded)\b", re.I), "provider_api_error"),
    (re.compile(r"\b(?:authentication|invalid|missing|expired)\s+(?:api\s+)?key\b|\b(?:api|authentication)\s+error\b", re.I), "api_authentication_error"),
    (re.compile(r"\b500\b.*\b(?:internal server error|server error)\b|\b(?:internal server error|server error)\b.*\b500\b", re.I), "http_5xx"),
    (re.compile(r"\b502\b|\b503\b|\b504\b"), "http_5xx"),
    (re.compile(r"Traceback \(most recent call last\):", re.I), "traceback"),
    (re.compile(r"\bERROR\b", re.I), "error"),
    (re.compile(r"\bEXCEPTION\b", re.I), "exception"),
    (re.compile(r"\bTRACEBACK\b", re.I), "traceback"),
    (re.compile(r"\bFATAL\b", re.I), "fatal"),
    (re.compile(r"\bCRITICAL\b", re.I), "critical"),
    (re.compile(r"Unhandled", re.I), "unhandled_exception"),
    (re.compile(r"uncaught", re.I), "uncaught_exception"),
    (re.compile(r"ECONNREFUSED", re.I), "connection_refused"),
    (re.compile(r"ECONNRESET", re.I), "connection_reset"),
    (re.compile(r"ETIMEDOUT", re.I), "timeout"),
    (re.compile(r"database.*error", re.I), "database_error"),
    (re.compile(r"connection.*database", re.I), "database_connection"),
]


def _classify(message):
    for pattern, classification in ERROR_PATTERNS:
        if pattern.search(message):
            return classification

    return None


def _severity(classification):
    if classification in {
        "http_500",
        "http_502",
        "http_503",
        "http_504",
        "fatal",
        "critical",
        "unhandled_exception",
        "uncaught_exception",
        "database_connection",
        "http_5xx",
        "provider_api_error",
        "api_authentication_error",
    }:
        return "critical"

    if classification in {
        "exception",
        "traceback",
        "connection_refused",
        "database_error",
        "timeout",
    }:
        return "high"

    return "medium"


SENSITIVE_PATTERNS = [
    (re.compile(r"\bBearer\s+[A-Za-z0-9._~+/=-]+", re.I), "Bearer [REDACTED]"),
    (re.compile(r"\bsk-(?:ant-)?[A-Za-z0-9_-]{12,}"), "[REDACTED_API_KEY]"),
    (re.compile(r"\b(api[_ -]?key|access[_ -]?token|secret)\s*[:=]\s*[^\s,;]+", re.I), r"\1=[REDACTED]"),
]


def _redact_sensitive(message):
    for pattern, replacement in SENSITIVE_PATTERNS:
        message = pattern.sub(replacement, message)
    return message


def _read_recent_lines(path, hours=24, now=None):
    file_path = Path(path)

    if not file_path.exists():
        return []

    now = now or datetime.now(timezone.utc)
    cutoff = now - timedelta(hours=hours)

    try:
        lines = file_path.read_text(
            encoding="utf-8",
            errors="replace",
        ).splitlines()
    except Exception:
        return []

    results = []

    for line in lines[-5000:]:
        # Skip dated entries outside the analysis window. Timestamp-less lines
        # are retained because many application log formats omit timestamps.
        timestamp = _parse_timestamp(line)
        if timestamp is not None and timestamp < cutoff:
            continue
        classification = _classify(line)

        if not classification:
            continue

        results.append({
            "message": _redact_sensitive(line[:2000]),
            "classification": classification,
            "severity": _severity(classification),
        })

    return results


def _parse_timestamp(line):
    match = re.search(r"\b(\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:?\d\d)?)", line)
    if not match:
        return None
    value = match.group(1).replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(value)
        return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed.astimezone(timezone.utc)
    except ValueError:
        return None


def collect_application_errors(hours=24):
    applications = []
    incidents = []

    for app in APPLICATION_LOGS:
        app_errors = []

        for log_path in app["logs"]:
            entries = _read_recent_lines(log_path, hours)

            for entry in entries:
                entry["log"] = log_path
                app_errors.append(entry)

        # Deduplicate identical messages from different collectors/logs.
        unique = []
        seen = set()

        for entry in app_errors:
            key = (
                entry["classification"],
                entry["message"],
            )

            if key in seen:
                continue

            seen.add(key)
            unique.append(entry)

        applications.append({
            "name": app["name"],
            "type": app["type"],
            "error_count": len(unique),
            "errors": unique[-100:],
        })

        critical_count = sum(
            1 for e in unique
            if e["severity"] == "critical"
        )

        high_count = sum(
            1 for e in unique
            if e["severity"] == "high"
        )
        medium_count = sum(1 for e in app_errors if e["severity"] == "medium")

        # Avoid creating incidents for one harmless error.
        # A single traceback or upstream API/HTTP 5xx is actionable. Generic
        # error words still require repetition to avoid alerting on harmless
        # one-off messages and expected validation errors.
        immediate = [e for e in unique if e["classification"] in {
            "traceback", "http_5xx", "provider_api_error", "api_authentication_error",
            "fatal", "unhandled_exception", "uncaught_exception",
        }]
        if immediate:
            first = immediate[-1]
            incidents.append({
                "id": f"application:{app['type']}:{first['classification']}",
                "severity": "critical",
                "type": "application_errors",
                "title": f"{app['name']} application error: {first['classification'].replace('_', ' ')}",
                "description": first["message"],
                "metadata": {
                    "application": app["name"], "type": app["type"],
                    "critical_count": critical_count, "high_count": high_count,
                    "classification": first["classification"], "log": first.get("log"),
                },
            })
        elif critical_count >= 3:
            incidents.append({
                "id": f"application:{app['type']}:critical-errors",
                "severity": "critical",
                "type": "application_errors",
                "title": f"{app['name']} has repeated critical errors",
                "description": (
                    f"{app['name']} produced {critical_count} "
                    f"critical application errors in the last {hours} hours."
                ),
                "metadata": {
                    "application": app["name"],
                    "type": app["type"],
                    "critical_count": critical_count,
                    "high_count": high_count,
                },
            })

        elif high_count >= 3:
            incidents.append({
                "id": f"application:{app['type']}:high-errors",
                "severity": "high",
                "type": "application_errors",
                "title": f"{app['name']} has repeated errors",
                "description": (
                    f"{app['name']} produced {high_count} "
                    f"high-severity errors in the last {hours} hours."
                ),
                "metadata": {
                    "application": app["name"],
                    "type": app["type"],
                    "critical_count": critical_count,
                    "high_count": high_count,
                },
            })
        elif medium_count >= 5:
            incidents.append({
                "id": f"application:{app['type']}:repeated-errors",
                "severity": "warning",
                "type": "application_errors",
                "title": f"{app['name']} has repeated application errors",
                "description": (
                    f"{app['name']} produced {medium_count} application errors "
                    f"in the last {hours} hours."
                ),
                "metadata": {
                    "application": app["name"], "type": app["type"],
                    "critical_count": critical_count, "high_count": high_count,
                    "medium_count": medium_count,
                },
            })

    return {
        "available": True,
        "window_hours": hours,
        "applications": applications,
        "incidents": incidents,
    }


if __name__ == "__main__":
    import json

    print(
        json.dumps(
            collect_application_errors(),
            indent=2,
        )
    )
