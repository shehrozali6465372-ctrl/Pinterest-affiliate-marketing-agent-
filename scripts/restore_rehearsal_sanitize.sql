-- Sanitization for the isolated Model 2 restore rehearsal ONLY.
-- Refuses to run unless the target-only safety marker has been created after import.
-- Never run this against production or a shared/staging database.

BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '60s';

DO $guard$
BEGIN
    IF to_regclass('public.restore_rehearsal_safety_marker') IS NULL THEN
        RAISE EXCEPTION 'ABORT: restore rehearsal safety marker table is missing';
    END IF;
    IF NOT EXISTS (
        SELECT 1
        FROM public.restore_rehearsal_safety_marker
        WHERE marker_key = 'pinterest-restore-rehearsal-20261209'
    ) THEN
        RAISE EXCEPTION 'ABORT: restore rehearsal safety marker does not match target';
    END IF;
END
$guard$;

-- Remove credential and opaque generation payloads entirely.
DELETE FROM public.pinterest_credentials;
DELETE FROM public.workflow_generation_reservations;
DELETE FROM public.pinterest_audience_insight_snapshots;
DELETE FROM public.pinterest_trend_snapshots;

-- Replace all account, board and provider identifiers with deterministic synthetic IDs.
UPDATE public.affiliate_publishing_schedules
SET account_id = 'synthetic-account-0001',
    timezone = 'UTC',
    board_name = 'Synthetic Board ' || id,
    board_description = 'Synthetic rehearsal board description';

UPDATE public.pin_publications
SET account_id = 'synthetic-account-0001',
    board_id = 'synthetic-board-' || id,
    pinterest_pin_id = CASE
        WHEN pinterest_pin_id IS NULL THEN NULL
        ELSE 'synthetic-pin-' || id
    END,
    error_code = NULL,
    response_metadata = NULL;

UPDATE public.pin_analytics_snapshots
SET pinterest_pin_id = 'synthetic-pin-' || publication_id,
    metrics = jsonb_strip_nulls(jsonb_build_object(
        'impression', CASE WHEN jsonb_typeof(metrics->'impression') = 'number' THEN metrics->'impression' END,
        'outbound_click', CASE WHEN jsonb_typeof(metrics->'outbound_click') = 'number' THEN metrics->'outbound_click' END,
        'pin_click', CASE WHEN jsonb_typeof(metrics->'pin_click') = 'number' THEN metrics->'pin_click' END,
        'save', CASE WHEN jsonb_typeof(metrics->'save') = 'number' THEN metrics->'save' END
    ));

UPDATE public.affiliate_pin_jobs
SET idempotency_key = 'synthetic-job-' || id,
    pinterest_pin_id = CASE
        WHEN pinterest_pin_id IS NULL THEN NULL
        ELSE 'synthetic-job-pin-' || id
    END,
    safe_error_code = NULL;

-- Replace product, affiliate and generated content fields. Keep IDs, relationships,
-- statuses, timestamps and numeric analytics so migration compatibility remains testable.
UPDATE public.affiliate_product_sources
SET product_name = 'Synthetic source product ' || id,
    product_details = 'Synthetic source details for restore rehearsal row ' || id,
    affiliate_url = 'https://example.invalid/source/' || id;

UPDATE public.products
SET product_name = 'Synthetic product ' || id,
    product_details = 'Synthetic product details for restore rehearsal row ' || id,
    image_url = NULL,
    affiliate_url = 'https://example.invalid/product/' || id,
    idempotency_key = NULL,
    request_fingerprint = NULL;

UPDATE public.content_versions
SET pin_idea = 'Synthetic pin idea ' || id,
    title = 'Synthetic pin title ' || id,
    description = 'Synthetic pin description ' || id,
    alt_text = 'Synthetic alt text ' || id;

-- Fail closed if any known sensitive source remains or the structural data was damaged.
DO $verify$
BEGIN
    IF EXISTS (SELECT 1 FROM public.pinterest_credentials) THEN
        RAISE EXCEPTION 'SANITIZATION FAILED: credential rows remain';
    END IF;
    IF EXISTS (SELECT 1 FROM public.workflow_generation_reservations) THEN
        RAISE EXCEPTION 'SANITIZATION FAILED: opaque generation payload rows remain';
    END IF;
    IF EXISTS (SELECT 1 FROM public.pinterest_audience_insight_snapshots)
       OR EXISTS (SELECT 1 FROM public.pinterest_trend_snapshots) THEN
        RAISE EXCEPTION 'SANITIZATION FAILED: provider insight/trend payloads remain';
    END IF;
    IF EXISTS (
        SELECT 1 FROM public.affiliate_publishing_schedules
        WHERE account_id <> 'synthetic-account-0001'
           OR timezone <> 'UTC'
           OR board_name NOT LIKE 'Synthetic Board %'
           OR board_description <> 'Synthetic rehearsal board description'
    ) THEN
        RAISE EXCEPTION 'SANITIZATION FAILED: schedule identifiers or free text remain';
    END IF;
    IF EXISTS (
        SELECT 1 FROM public.pin_publications
        WHERE account_id <> 'synthetic-account-0001'
           OR board_id NOT LIKE 'synthetic-board-%'
           OR response_metadata IS NOT NULL
           OR error_code IS NOT NULL
           OR (pinterest_pin_id IS NOT NULL AND pinterest_pin_id NOT LIKE 'synthetic-pin-%')
    ) THEN
        RAISE EXCEPTION 'SANITIZATION FAILED: publication identifiers or provider metadata remain';
    END IF;
    IF EXISTS (
        SELECT 1 FROM public.pin_analytics_snapshots
        WHERE pinterest_pin_id NOT LIKE 'synthetic-pin-%'
           OR EXISTS (
               SELECT 1 FROM jsonb_each(metrics) AS m(key, value)
               WHERE key NOT IN ('impression', 'outbound_click', 'pin_click', 'save')
                  OR jsonb_typeof(value) <> 'number'
           )
    ) THEN
        RAISE EXCEPTION 'SANITIZATION FAILED: analytics contains non-approved fields or values';
    END IF;
    IF EXISTS (
        SELECT 1 FROM public.affiliate_pin_jobs
        WHERE idempotency_key NOT LIKE 'synthetic-job-%'
           OR (pinterest_pin_id IS NOT NULL AND pinterest_pin_id NOT LIKE 'synthetic-job-pin-%')
           OR safe_error_code IS NOT NULL
    ) THEN
        RAISE EXCEPTION 'SANITIZATION FAILED: job identifiers or diagnostics remain';
    END IF;
    IF EXISTS (
        SELECT 1 FROM public.affiliate_product_sources
        WHERE product_name NOT LIKE 'Synthetic source product %'
           OR product_details NOT LIKE 'Synthetic source details %'
           OR affiliate_url NOT LIKE 'https://example.invalid/%'
    ) OR EXISTS (
        SELECT 1 FROM public.products
        WHERE product_name NOT LIKE 'Synthetic product %'
           OR product_details NOT LIKE 'Synthetic product details %'
           OR image_url IS NOT NULL
           OR affiliate_url NOT LIKE 'https://example.invalid/%'
           OR idempotency_key IS NOT NULL
           OR request_fingerprint IS NOT NULL
    ) OR EXISTS (
        SELECT 1 FROM public.content_versions
        WHERE pin_idea NOT LIKE 'Synthetic pin idea %'
           OR title NOT LIKE 'Synthetic pin title %'
           OR description NOT LIKE 'Synthetic pin description %'
           OR alt_text NOT LIKE 'Synthetic alt text %'
    ) THEN
        RAISE EXCEPTION 'SANITIZATION FAILED: product/content free text or URLs remain';
    END IF;
END
$verify$;

COMMIT;
