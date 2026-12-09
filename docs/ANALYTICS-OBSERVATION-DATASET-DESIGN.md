# Pinterest Analytics Observation Dataset — Design

**Status:** design proposal only; no schema migration or production change in this step  
**Prepared:** 2026-12-09  
**Scope:** Pinterest Affiliate Marketing Agent / Learning Loop

## 1. Verified provider contract

The current Learning Loop calls `GET /pins/{pin_id}/analytics` with date-only `start_date`, `end_date`, and `metric_types` parameters. On the current `main` baseline, the date values are derived from Python `date.today()` and therefore follow the Render process/host local timezone; they are not guaranteed to be UTC. The official Pinterest-generated client schema describes the response as a `PinAnalyticsMetricsResponse` with:

- `daily_metrics`: an array of dated metric records;
- `summary_metrics`: metrics aggregated over the requested period;
- optional lifetime metrics.

Each daily record has an optional `date` documented as UTC `YYYY-MM-DD`, an optional `data_status`, and a map of daily metric names to values. The provider's `data_status` values include `READY`, `ESTIMATE`, `PROCESSING`, and multiple `BEFORE_*` / threshold states. Preserve unknown future values rather than constraining the database to today's enum list.

The request's date range is limited to the provider's 90-day lookback/range rules. Daily ingestion must therefore run regularly; a one-time historical backfill cannot recover observations older than the provider retention window.

**Current-code date-boundary distinction:** on the current `main` baseline, `app/learning.py` uses `date.today()` for request bounds, so the summary request window follows the Render process/host local timezone and is not guaranteed to be UTC. The daily observation date itself must still come from Pinterest's provider `daily_metrics[].date` (UTC). PR #81 contains a feature-branch change to an explicit UTC date helper, but until that change is merged and deployed, documentation and operational reports must describe the existing request bounds as host-local.

**Important distinction:** the optional `pin_metrics` parameter on Pin metadata endpoints supplies rolling 90-day/lifetime summaries (including rolling windows such as one-day, seven-day and 30-day summaries). Those summaries are not a substitute for the dated `daily_metrics` array.

The official organic analytics guide also describes `GET /pins/analytics` as a multi-Pin endpoint supporting up to 100 Pin IDs, but the official generated client currently marks that endpoint as **beta and not available to all apps**. Do not switch the production collector to it until access is explicitly verified for this Pinterest app. The existing single-Pin endpoint remains the supported baseline.

## 2. Current data gap

- Production `pin_analytics_snapshots` stores one JSON metrics object per Pin and requested period.
- Current Learning Loop parsing extracts summary metrics; it does not persist the provider's `daily_metrics` array.
- The latest audit found 1,550 rolling snapshots across 97 unique Pins and 41 overlapping period windows, with no daily observation rows.
- Overlapping 30-day summaries are correlated and must not be treated as independent daily training examples or summed together.

Keep `pin_analytics_snapshots` unchanged for compatibility and existing descriptive reporting.

## 3. Proposed immutable daily-observation schema

Proposed future table: `pin_analytics_daily_observations`.

| Column | Proposed type | Meaning |
|---|---|---|
| `id` | `BIGSERIAL PRIMARY KEY` | Observation row identity |
| `run_id` | `BIGINT NOT NULL` | FK to `learning_loop_runs`; identifies the ingestion run |
| `publication_id` | `BIGINT NOT NULL` | FK to `pin_publications` |
| `pinterest_pin_id` | `TEXT NOT NULL` | Provider Pin ID retained for audit/query |
| `observation_date` | `DATE NOT NULL` | Provider daily metric date in UTC |
| `data_status` | `TEXT NULL` | Provider status for this date; preserve unknown values |
| `metrics` | `JSONB NOT NULL` | Only requested daily metric names and numeric/null values |
| `fetched_at` | `TIMESTAMPTZ NOT NULL DEFAULT now()` | When this version was ingested |

Constraints/indexes proposed:

- `UNIQUE (run_id, publication_id, observation_date)` to prevent duplicate dates within one ingestion run.
- `CHECK (jsonb_typeof(metrics) = 'object')` and a bounded `data_status` length.
- Index `(publication_id, observation_date DESC, fetched_at DESC)` for Pin history; index `run_id` for run-level reconciliation.
- Insert-only semantics: do not update an existing observation. A later run that receives a corrected or finalized value creates a new version with a new `run_id` and `fetched_at`.
- The run row supplies account and requested period; the per-Pin result row supplies the sanitized request ID. Avoid duplicating those values unless query performance later proves it necessary.

The exact FK delete/retention policy must be decided before migration. Existing `pin_analytics_snapshots` cascade from `pin_publications`; the daily dataset should not silently introduce a different product-deletion policy.

## 4. Data-status and quality rules

1. Store every provider daily record and its `data_status`; do not convert `PROCESSING`, `ESTIMATE`, `BEFORE_*`, threshold, or unknown statuses into zero metrics.
2. Only `READY` rows are eligible for the first training dataset. Keep other statuses for diagnostics and possible later reconciliation.
3. A missing date is missing coverage, not zero activity.
4. Track coverage by Pin, UTC date, metric, run, and status. Report gaps before model fitting.
5. Keep summary-period snapshots for compatibility, but never sum overlapping summary windows to manufacture daily values.
6. Use the provider's UTC date, not the server's local date.
7. Ingest at least daily while the provider's 90-day history is available; record missed collection windows explicitly.
8. Do not use a Pin's local publication-row `created_at` as its provider creation timestamp.

## 5. Publication-time anchor required for age-based labels

`pin_publications` currently records the local publication attempt timestamps and Pin ID, but does not persist the provider Pin's `created_at` field. The official Pin model exposes `created_at` as a read-only timestamp, and the Create Pin operation returns a `Pin` model.

Before building age-based cohorts, add a provider-sourced `pinterest_created_at TIMESTAMPTZ` to the publication record. Existing successful publish records already retain the provider's string timestamp at `response_metadata.created_at` when the Create Pin response included it. The additive migration must first backfill `pinterest_created_at` from that existing metadata for valid timezone-aware timestamps (using a safe cast so malformed historical values remain NULL and cannot abort the migration). For rows with no valid stored provider timestamp, the publisher should obtain it through the read-only `GET /pins/{pin_id}` endpoint; the feature implementation may also use this as a best-effort fallback for new publications whose Create response omits the field. Until a valid provider timestamp is present, exclude that Pin from age-window training rather than substituting local row timestamps.

## 6. Provisional prediction target and leakage boundary

Proposed first target, subject to data-volume review:

- **Features:** daily metrics from UTC dates `publication_date + 1` through `publication_date + 7`.
- **Prediction cutoff:** end of UTC date `publication_date + 7`.
- **Primary label:** whether the Pin receives at least one `OUTBOUND_CLICK` on dates `publication_date + 8` through `publication_date + 30` (inclusive).
- **Secondary label:** the count of `OUTBOUND_CLICK` over that same target window.

Use only `READY` daily observations available at or before the cutoff as features. Do not use target-window data, later snapshots, or overlapping summary aggregates in features. Require the full target window to have elapsed before assigning a negative label; incomplete future coverage is an unknown label, not zero.

This target predicts later outbound-click activity from the first week's performance. It is not a claim that the current 97-Pin dataset is sufficient to train a model.

## 7. Evaluation and training gates

- Produce a data-quality report first: unique Pins, complete feature windows, complete target windows, status distribution, missing dates, and positive/negative label counts.
- Split by publication time (chronological train/validation/test); all observations for one Pin must remain in one split.
- Start with an interpretable baseline and compare against a prevalence-only baseline. For the binary label, report PR-AUC and calibration/Brier score; retain count metrics for a later count-model comparison.
- Set minimum sample and positive-label thresholds only after the real label distribution is measured. Do not invent thresholds or train on the current overlapping snapshots.
- Keep all predictions offline/shadow until a separate owner-approved promotion gate. Model training remains disabled; no LLM fine-tuning.

## 8. Implementation sequence and approval boundary

1. Complete and release the Learning Loop telemetry change (PR #79) only after its separate migration/deployment approvals.
2. Add parser tests for daily metrics, all known `data_status` classes, missing dates, duplicate dates, malformed values, and secret-safe persistence.
3. Add a disposable-PostgreSQL integration test for immutable daily rows and run/publication joins.
4. Review and approve the proposed schema and provider-created timestamp field.
5. Only after explicit owner approval, add the next migration and code on a feature branch; preserve `pin_analytics_snapshots`.
6. After a separately approved deployment, allow natural scheduled ingestion to populate daily observations. Do not manually invoke the production Learning Loop as a test.
7. Build the data-quality report before considering any predictive baseline.

## 9. Official references

- [Pinterest Organic analytics guide](https://developers.pinterest.com/docs/content/analytics/)
- [Pinterest generated API client — PinAnalyticsMetricsResponse](https://github.com/pinterest/pinterest-python-generated-api-client/blob/main/docs/PinAnalyticsMetricsResponse.md)
- [Pinterest generated API client — daily metric record schema](https://github.com/pinterest/pinterest-python-generated-api-client/blob/main/docs/PinAnalyticsMetricsResponseDailyMetrics.md)
- [Pinterest generated API client — data-status values](https://github.com/pinterest/pinterest-python-generated-api-client/blob/main/docs/DataStatus.md)
- [Pinterest generated API client — Pin model](https://github.com/pinterest/pinterest-python-generated-api-client/blob/main/docs/Pin.md)
- [Pinterest generated API client — Pins API operations](https://github.com/pinterest/pinterest-python-generated-api-client/blob/main/docs/PinsApi.md)
- [Pinterest Get Pin API reference](https://developers.pinterest.com/docs/api/v5/pins-get/)
