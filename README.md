# DSE Sentinel

DSE Sentinel monitors the host and configured applications. A running API process does not by itself mean monitored applications are healthy: `/health` reports `degraded` while active incidents exist and includes a separate `process_status` liveness value.

## Application and deployment findings

The background collector analyzes configured application logs, newly observed system journal errors, configured HTTP health checks, systemd/PM2 state, and the latest deployment webhook runs. Application log findings include Python tracebacks, HTTP 5xx responses, Anthropic/Claude and other API failures, authentication/key failures, fatal and uncaught exceptions, and repeated lower-severity errors. A single traceback, API authentication failure, or explicit 5xx raises a critical incident; repeated generic errors must meet configured count thresholds. Active incident IDs are deduplicated, notifications have a 15-minute per-ID cooldown, and incidents resolve after the corresponding condition clears from the analysis window.

The API exposes findings through:

- `GET /api/incidents` for status, active incidents, recent events, and history.
- `GET /api/application-errors` for per-application log findings and classifications.
- `GET /api/overview` for application health, log analysis, deployment state, and incidents together.
- `GET /health` for API liveness plus monitored-state status (`ok`, `degraded`, or `unknown`).

Application log paths and HTTP checks are configured in `agent/collectors/application_errors.py` and `agent/application_config.py`; deployment webhook log paths are configured in `agent/collectors/deployment_state.py`.

## Phone push and email fallback

Sentinel supports [ntfy](https://ntfy.sh/) push. Install the ntfy app on the phone, choose a long random private topic, subscribe to that topic in the app, and set `NTFY_TOPIC` for Sentinel to the same value. A private topic name acts like a password: do not publish it or commit it. For authenticated or self-hosted ntfy, set `NTFY_SERVER_URL` and optionally `NTFY_TOKEN` as environment variables. Sentinel does not create an account or topic.

When `NTFY_TOPIC` is set, Sentinel sends push notifications first. If push delivery fails, it attempts email. If ntfy is not configured, email remains the delivery path. Email requires `RESEND_API_KEY` and `SENTINEL_EMAIL_TO`; `SENTINEL_EMAIL_FROM` and `SENTINEL_HOSTNAME` are optional. Configure these in the service environment or a protected environment file, never in source control. `agent/.env.example` lists the supported variables without credentials.

The current notification cooldown is 900 seconds per incident ID.

## Checks

From the `agent` directory, run the standard-library test suite:

```sh
python -m unittest discover -s ../tests -v
```

Runtime dependencies are listed in `agent/requirements.txt`.
