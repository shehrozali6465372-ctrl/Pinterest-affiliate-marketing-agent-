# Pinterest Learning Loop — Run Telemetry and Bounded Collection

## Purpose

The production Learning Loop currently ingests real Pinterest analytics and computes descriptive aggregates. It does not train or deploy a predictive model. Recent scheduled runs have returned partial failures, but the exact provider/request/database failure causes were not durably recorded. This change adds evidence needed to diagnose those failures; it does not claim to identify the historical root cause.

## Durable records

Migration `018_create_learning_loop_run_telemetry.sql` adds:

- `learning_loop_runs`: account, requested date period, start/completion timestamps, terminal status, selected/checked/succeeded/failed/deferred Pin counts, snapshots saved, elapsed milliseconds, and a JSON summary containing safe error-code counts.
- `learning_loop_pin_results`: one result per selected publication and run, with succeeded/failed/deferred status, failure stage, sanitized provider HTTP status/request ID, retry count, and whether a snapshot was saved.

Successful analytics snapshots and their per-Pin success receipt are written in one database transaction. Failed provider/payload/persistence outcomes are recorded separately. Raw provider response bodies, access tokens, refresh tokens, and exception messages are not stored in telemetry.

## Failure classification

| Stage | Safe error examples |
|---|---|
| Pinterest HTTP | `provider_http_error`, `provider_rate_limited`, `provider_server_error` |
| Timeout / transport | `provider_timeout`, `provider_transport_error` |
| Retry budget | `retry_budget_exhausted`, `retry_after_exceeds_budget` |
| Payload | `malformed_analytics_payload` |
| Database | `analytics_snapshot_persistence_failed` |
| Overall run | `run_budget_exhausted`, `telemetry_result_persistence_failed` |

Provider request IDs are accepted only from an allowlist of request-ID headers, constrained to a short identifier character set and length, and rejected if they contain the access token.

## Retry and runtime limits

- Analytics GET requests are idempotent and use at most 3 attempts per Pin.
- Retryable responses are HTTP 429 and 5xx; timeouts and transport errors also receive bounded retries.
- `Retry-After` is respected. Values above the 8-second retry cap are not retried in this run.
- The entire Learning Loop request has an 85-second budget. The workflow HTTP timeout is 180 seconds and its job timeout remains 5 minutes, allowing for the Render Free cold start plus bounded processing.
- Per-request timeout is bounded by both the configured 10-second request timeout and the remaining run budget.
- Pins not attempted before the deadline are durably marked `deferred`; a Pin with an attempted request whose retry cannot fit the remaining budget is marked failed with a safe retry-budget code.

## Partial-failure contract

The endpoint reports selected, checked, succeeded, failed, deferred, and snapshots-saved counts. Any failed or deferred Pin makes `ok=false`; successful snapshots are retained. The scheduled workflow prints the run ID, counts, and safe error-code summary, then fails the run intentionally when `ok` is false. A partial collection is never reported as a fully successful run.

## Verification and release boundary

- Unit tests cover 429/`Retry-After`, repeated 5xx, timeout, transport failure, malformed payloads, snapshot persistence failure, partial success, run-budget exhaustion, request-ID sanitization, and secret redaction.
- A disposable-PostgreSQL integration test creates a synthetic successful publication, mocks only the Pinterest analytics GET, executes the Learning Loop, and verifies durable run/per-Pin/snapshot rows.
- No Pinterest Pin or Board write API is used by these tests.
- The migration and code are feature-branch changes only. No production migration, production Learning Loop invocation, credential rotation, or deployment is authorized or performed by this change.
- Predictive model training remains disabled (`model_trained=false`).

After separate owner approval for migration and deployment, the first natural scheduled Learning Loop run should be inspected read-only through `learning_loop_runs` and `learning_loop_pin_results`. Do not force OAuth expiry or manually invoke the production Learning Loop to manufacture evidence.
