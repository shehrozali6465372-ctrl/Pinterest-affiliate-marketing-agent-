# Pinterest Daily Analytics Observation Dataset — Implementation

**Status:** implemented on `feat/daily-analytics-observations`; not merged or deployed.  
**Base:** Learning Loop telemetry branch `fix/learning-loop-failure-telemetry` at `3f9dd70505ad15be79a4949bd0718ff32cee9af1`.

## Implemented

- Migration `019_create_daily_analytics_observations.sql` adds `pin_analytics_daily_observations`, linked to `learning_loop_runs` and `pin_publications`, with the existing publication/snapshot cascade retention semantics.
- Rows are unique per `(run_id, publication_id, observation_date)`. The application only inserts daily observations; a later run creates a new version rather than overwriting a previous observation.
- `data_status` is nullable text with a length bound. Known and unknown provider values are retained; no enum constraint is used.
- Metrics are stored as a JSON object containing the requested metrics only. Missing metrics remain JSON null; they are never converted to zero.
- Daily records are parsed from the provider's dated response, including metric-keyed response groups. Conflicting statuses/values, duplicate dates within a response group, malformed dates, and invalid metric values fail closed as an analytics payload error.
- Daily rows, the existing period snapshot, and per-Pin telemetry are persisted in one database transaction.
- Run and per-Pin telemetry include daily-observation counts.
- Learning Loop date boundaries now use UTC rather than the server's local timezone.
- `pin_publications.pinterest_created_at` is populated only from a valid timezone-aware provider `created_at`: first from the Pin creation response, then via a best-effort read-only `GET /pins/{pin_id}` fallback if creation omits it. Failed/malformed read-back leaves the field null; local attempt timestamps are not substituted and a successful publication is not downgraded because the optional read-back failed.
- Existing `pin_analytics_snapshots` remains unchanged. The beta multi-Pin analytics endpoint is not used.

## Explicit limitations

- This branch depends on PR #79's migration 018 and telemetry implementation. Neither PR #79 nor this branch is merged/deployed.
- Migration 019 has not been applied to production Neon. No production Learning Loop was invoked.
- Migration 019 backfills valid timezone-aware provider timestamps from existing `response_metadata.created_at` values using PostgreSQL `pg_input_is_valid`; malformed/missing values remain NULL without aborting the migration. The new PostgreSQL migration test verifies valid backfill, malformed/missing preservation, and that an existing non-null provider timestamp is not overwritten. Historical rows with no valid metadata timestamp remain excluded from age-window training until a safe read-only provider lookup is performed.
- Missing daily dates remain missing, not zero. Only `READY` observations may be considered for the first training dataset.
- Predictive training remains disabled (`model_trained=false`). No model was fitted or promoted.
- Disposable PostgreSQL integration and full-suite verification must pass in GitHub Actions before this branch is considered complete.
