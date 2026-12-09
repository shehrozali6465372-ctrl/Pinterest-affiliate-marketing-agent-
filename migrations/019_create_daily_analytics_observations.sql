-- Persist provider-dated daily observations alongside the legacy period snapshots.
-- Both foreign keys use the existing publication/snapshot cascade retention semantics.
ALTER TABLE pin_publications
    ADD COLUMN IF NOT EXISTS pinterest_created_at TIMESTAMPTZ;

-- Backfill provider-created timestamps already retained in successful publish
-- metadata. pg_input_is_valid makes malformed historical values non-fatal;
-- rows without a valid provider timestamp remain NULL for later read-only lookup.
UPDATE pin_publications
SET pinterest_created_at = (response_metadata ->> 'created_at')::timestamptz
WHERE pinterest_created_at IS NULL
  AND jsonb_typeof(response_metadata) = 'object'
  AND response_metadata ? 'created_at'
  AND pg_input_is_valid(response_metadata ->> 'created_at', 'timestamptz');

ALTER TABLE learning_loop_runs
    ADD COLUMN IF NOT EXISTS daily_observations_saved INTEGER NOT NULL DEFAULT 0
        CHECK (daily_observations_saved >= 0);

ALTER TABLE learning_loop_pin_results
    ADD COLUMN IF NOT EXISTS daily_observations_saved INTEGER NOT NULL DEFAULT 0
        CHECK (daily_observations_saved >= 0);

CREATE TABLE IF NOT EXISTS pin_analytics_daily_observations (
    id BIGSERIAL PRIMARY KEY,
    run_id BIGINT NOT NULL REFERENCES learning_loop_runs(id) ON DELETE CASCADE,
    publication_id BIGINT NOT NULL REFERENCES pin_publications(id) ON DELETE CASCADE,
    pinterest_pin_id TEXT NOT NULL,
    observation_date DATE NOT NULL,
    data_status TEXT CHECK (data_status IS NULL OR char_length(data_status) <= 80),
    metrics JSONB NOT NULL CHECK (jsonb_typeof(metrics) = 'object'),
    fetched_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (run_id, publication_id, observation_date)
);

CREATE INDEX IF NOT EXISTS pin_analytics_daily_pin_date_fetched_idx
    ON pin_analytics_daily_observations (publication_id, observation_date DESC, fetched_at DESC);
CREATE INDEX IF NOT EXISTS pin_analytics_daily_run_idx
    ON pin_analytics_daily_observations (run_id);
