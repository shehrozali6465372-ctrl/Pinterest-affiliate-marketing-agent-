CREATE TABLE IF NOT EXISTS learning_loop_runs (
    id BIGSERIAL PRIMARY KEY,
    account_id TEXT NOT NULL,
    period_start DATE NOT NULL,
    period_end DATE NOT NULL,
    status TEXT NOT NULL DEFAULT 'running'
        CHECK (status IN ('running', 'succeeded', 'partial', 'failed', 'incomplete', 'empty')),
    started_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    completed_at TIMESTAMPTZ,
    pins_selected INTEGER NOT NULL DEFAULT 0 CHECK (pins_selected >= 0),
    pins_checked INTEGER NOT NULL DEFAULT 0 CHECK (pins_checked >= 0),
    pins_succeeded INTEGER NOT NULL DEFAULT 0 CHECK (pins_succeeded >= 0),
    pins_failed INTEGER NOT NULL DEFAULT 0 CHECK (pins_failed >= 0),
    pins_deferred INTEGER NOT NULL DEFAULT 0 CHECK (pins_deferred >= 0),
    snapshots_saved INTEGER NOT NULL DEFAULT 0 CHECK (snapshots_saved >= 0),
    safe_error_summary JSONB NOT NULL DEFAULT '{}'::jsonb,
    elapsed_ms BIGINT CHECK (elapsed_ms IS NULL OR elapsed_ms >= 0),
    CHECK (period_start <= period_end),
    CHECK (pins_checked <= pins_selected),
    CHECK (pins_succeeded + pins_failed <= pins_checked),
    CHECK (pins_deferred <= pins_selected)
);

CREATE INDEX IF NOT EXISTS learning_loop_runs_account_started_idx
    ON learning_loop_runs (account_id, started_at DESC);
CREATE INDEX IF NOT EXISTS learning_loop_runs_status_started_idx
    ON learning_loop_runs (status, started_at DESC);

CREATE TABLE IF NOT EXISTS learning_loop_pin_results (
    id BIGSERIAL PRIMARY KEY,
    run_id BIGINT NOT NULL REFERENCES learning_loop_runs(id) ON DELETE CASCADE,
    publication_id BIGINT NOT NULL REFERENCES pin_publications(id) ON DELETE CASCADE,
    pinterest_pin_id TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('succeeded', 'failed', 'deferred')),
    failure_stage TEXT CHECK (
        failure_stage IS NULL OR failure_stage IN (
            'pinterest_request', 'pinterest_http_error', 'pinterest_timeout', 'pinterest_transport_error',
            'analytics_payload', 'database_persistence', 'run_budget'
        )
    ),
    http_status SMALLINT CHECK (http_status IS NULL OR http_status BETWEEN 100 AND 599),
    provider_request_id TEXT CHECK (provider_request_id IS NULL OR char_length(provider_request_id) <= 128),
    safe_error_code TEXT CHECK (safe_error_code IS NULL OR char_length(safe_error_code) <= 80),
    retry_attempts SMALLINT NOT NULL DEFAULT 0 CHECK (retry_attempts BETWEEN 0 AND 10),
    snapshot_saved BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (run_id, publication_id),
    CHECK (status <> 'succeeded' OR (snapshot_saved = TRUE AND failure_stage IS NULL)),
    CHECK (status <> 'failed' OR (snapshot_saved = FALSE AND failure_stage IS NOT NULL)),
    CHECK (status <> 'deferred' OR (snapshot_saved = FALSE AND failure_stage = 'run_budget'))
);

CREATE INDEX IF NOT EXISTS learning_loop_pin_results_run_idx
    ON learning_loop_pin_results (run_id, status);
CREATE INDEX IF NOT EXISTS learning_loop_pin_results_pin_idx
    ON learning_loop_pin_results (pinterest_pin_id, created_at DESC);

-- Support fair per-Pin selection by last actual provider attempt. Deferred
-- rows are excluded by the query and do not advance a Pin's attempt timestamp.
CREATE INDEX IF NOT EXISTS learning_loop_pin_results_publication_attempt_idx
    ON learning_loop_pin_results (publication_id, created_at DESC)
    WHERE status IN ('succeeded', 'failed');
