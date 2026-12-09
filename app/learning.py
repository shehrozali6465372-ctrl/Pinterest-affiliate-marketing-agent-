"""Real Pinterest analytics ingestion and evidence-based evaluation (no fabricated ML)."""
from __future__ import annotations

from collections import Counter
from datetime import date, datetime, timedelta, timezone
import hmac
import json
import math
import re
import time

import httpx
import psycopg
from cryptography.exceptions import InvalidTag
from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, Field

from app.config import settings
from app.credential_vault import TokenEncryptionConfigurationError, get_pinterest_credential
from app.database import DatabaseConfigurationError
from app.provider_retry import retry_delay_seconds

router = APIRouter(prefix="/learning-loop", tags=["learning-loop"])
METRICS = ["IMPRESSION", "SAVE", "PIN_CLICK", "OUTBOUND_CLICK"]


def _require_api_key(x_api_key: str | None = Header(default=None, alias="X-API-Key")) -> None:
    if not settings.app_api_key or not x_api_key or not hmac.compare_digest(x_api_key, settings.app_api_key):
        raise HTTPException(status_code=401, detail="Valid X-API-Key header required.")


class LearningRequest(BaseModel):
    account_id: str = Field(min_length=1, max_length=200)
    period_days: int = Field(default=30, ge=1, le=90)


def _number(value: object) -> float:
    """Parse an explicitly returned metric; never turn missing/invalid data into fake zeroes."""
    if isinstance(value, dict):
        value = value.get("value", value.get("count"))
    if value is None or isinstance(value, bool):
        raise ValueError("Pinterest analytics metric is missing or invalid")
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("Pinterest analytics metric is missing or invalid") from exc
    if not math.isfinite(number) or number < 0:
        raise ValueError("Pinterest analytics metric is outside the valid range")
    return number

def _extract_metrics(raw: dict[str, object]) -> dict[str, float | None]:
    """Keep absent Pinterest metrics unknown; only explicit numeric values become numbers."""
    summary = raw.get("summary_metrics")
    if summary is not None and not isinstance(summary, dict):
        raise ValueError("Pinterest analytics summary_metrics has an unexpected shape")

    metrics: dict[str, float | None] = {}
    for metric in METRICS:
        value = None
        if isinstance(summary, dict):
            value = summary.get(metric, summary.get(metric.lower()))
        else:
            value = raw.get(metric, raw.get(metric.lower()))
            if isinstance(value, dict):
                nested_summary = value.get("summary_metrics")
                if not isinstance(nested_summary, dict):
                    raise ValueError("Pinterest analytics response omitted summary metrics")
                value = nested_summary.get(metric, nested_summary.get(metric.lower()))
        metrics[metric.lower()] = None if value is None else _number(value)
    return metrics


def _extract_daily_observations(raw: dict[str, object]) -> list[dict[str, object]]:
    """Parse provider-dated daily metrics without inventing dates, zeroes, or statuses."""
    if "daily_metrics" in raw:
        sources = [raw]
    else:
        sources = [
            value for value in raw.values()
            if isinstance(value, dict) and "daily_metrics" in value
        ]
    if not sources:
        return []

    merged: dict[date, dict[str, object]] = {}
    for source in sources:
        daily_metrics = source.get("daily_metrics")
        if daily_metrics is None:
            continue
        if not isinstance(daily_metrics, list) or len(daily_metrics) > 100:
            raise ValueError("Pinterest daily_metrics has an unexpected shape")
        seen_in_source: set[date] = set()
        for record in daily_metrics:
            if not isinstance(record, dict):
                raise ValueError("Pinterest daily metric record has an unexpected shape")
            raw_date = record.get("date")
            if not isinstance(raw_date, str):
                raise ValueError("Pinterest daily metric date is missing or invalid")
            try:
                observation_date = date.fromisoformat(raw_date)
            except ValueError as exc:
                raise ValueError("Pinterest daily metric date is invalid") from exc
            if observation_date.isoformat() != raw_date:
                raise ValueError("Pinterest daily metric date must use UTC YYYY-MM-DD")
            if observation_date in seen_in_source:
                raise ValueError("duplicate daily metric date")
            seen_in_source.add(observation_date)

            status = record.get("data_status")
            if status is not None and (not isinstance(status, str) or len(status) > 80):
                raise ValueError("Pinterest daily metric data_status is invalid")
            raw_values = record.get("metrics")
            if raw_values is None:
                raw_values = {}
            if not isinstance(raw_values, dict):
                raise ValueError("Pinterest daily metric values have an unexpected shape")

            existing = merged.get(observation_date)
            if existing is None:
                existing = {
                    "observation_date": observation_date,
                    "data_status": status,
                    "metrics": {metric.lower(): None for metric in METRICS},
                }
                merged[observation_date] = existing
            elif status is not None:
                previous_status = existing["data_status"]
                if previous_status is not None and previous_status != status:
                    raise ValueError("conflicting daily metric data_status values for date")
                existing["data_status"] = status

            values = existing["metrics"]
            for metric in METRICS:
                value = raw_values.get(metric, raw_values.get(metric.lower()))
                parsed = None if value is None else _number(value)
                key = metric.lower()
                if parsed is not None and values[key] is not None and values[key] != parsed:
                    raise ValueError("conflicting daily metric values for date")
                if parsed is not None:
                    values[key] = parsed

    return [merged[day] for day in sorted(merged)]


def _utc_today() -> date:
    """Return the provider's required UTC date boundary, independent of server locale."""
    return datetime.now(timezone.utc).date()


LEARNING_LOOP_BUDGET_SECONDS = 85.0
PIN_ANALYTICS_TIMEOUT_SECONDS = 10.0
PIN_ANALYTICS_CONNECT_TIMEOUT_SECONDS = 5.0
PIN_ANALYTICS_MAX_ATTEMPTS = 3
PIN_ANALYTICS_MAX_RETRY_AFTER_SECONDS = 8.0


def _safe_provider_request_id(
    response: httpx.Response | object | None, *, secret: str | None = None
) -> str | None:
    """Retain only a bounded, identifier-shaped provider request ID, never a credential."""
    headers = getattr(response, "headers", {}) if response is not None else {}
    if not hasattr(headers, "get"):
        return None
    for header in ("x-request-id", "request-id", "x-correlation-id"):
        value = headers.get(header)
        if (
            isinstance(value, str)
            and 1 <= len(value) <= 128
            and re.fullmatch(r"[A-Za-z0-9._:-]+", value)
            and not (secret and secret in value)
        ):
            return value
    return None


def _start_learning_run(connection_factory, account_id: str, period_start: date, period_end: date) -> int:
    with connection_factory() as conn:
        row = conn.execute(
            """INSERT INTO learning_loop_runs (account_id, period_start, period_end)
               VALUES (%s, %s, %s) RETURNING id""",
            (account_id, period_start, period_end),
        ).fetchone()
    if not row or row.get("id") is None:
        raise RuntimeError("Learning Loop run record was not created")
    return int(row["id"])


def _set_learning_run_selection(connection_factory, run_id: int, pins_selected: int) -> None:
    with connection_factory() as conn:
        conn.execute(
            "UPDATE learning_loop_runs SET pins_selected = %s WHERE id = %s",
            (pins_selected, run_id),
        )


def _insert_learning_pin_result(
    conn,
    run_id: int,
    pin: dict[str, object],
    *,
    status: str,
    failure_stage: str | None = None,
    http_status: int | None = None,
    request_id: str | None = None,
    safe_error_code: str | None = None,
    retry_attempts: int = 0,
    snapshot_saved: bool = False,
    daily_observations_saved: int = 0,
) -> None:
    conn.execute(
        """INSERT INTO learning_loop_pin_results
           (run_id, publication_id, pinterest_pin_id, status, failure_stage,
            http_status, provider_request_id, safe_error_code, retry_attempts, snapshot_saved,
            daily_observations_saved)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
           ON CONFLICT (run_id, publication_id) DO UPDATE SET
             status = EXCLUDED.status,
             failure_stage = EXCLUDED.failure_stage,
             http_status = EXCLUDED.http_status,
             provider_request_id = EXCLUDED.provider_request_id,
             safe_error_code = EXCLUDED.safe_error_code,
             retry_attempts = EXCLUDED.retry_attempts,
             snapshot_saved = EXCLUDED.snapshot_saved,
             daily_observations_saved = EXCLUDED.daily_observations_saved,
             created_at = now()""",
        (
            run_id, pin["publication_id"], pin["pinterest_pin_id"], status,
            failure_stage, http_status, request_id, safe_error_code, retry_attempts,
            snapshot_saved, daily_observations_saved,
        ),
    )
    conn.execute(
        """UPDATE learning_loop_runs SET
             pins_checked = pins_checked + CASE WHEN %s IN ('succeeded', 'failed') THEN 1 ELSE 0 END,
             pins_succeeded = pins_succeeded + CASE WHEN %s = 'succeeded' THEN 1 ELSE 0 END,
             pins_failed = pins_failed + CASE WHEN %s = 'failed' THEN 1 ELSE 0 END,
             pins_deferred = pins_deferred + CASE WHEN %s = 'deferred' THEN 1 ELSE 0 END,
             snapshots_saved = snapshots_saved + CASE WHEN %s THEN 1 ELSE 0 END,
             daily_observations_saved = daily_observations_saved + %s
           WHERE id = %s""",
        (status, status, status, status, snapshot_saved, daily_observations_saved, run_id),
    )


def _persist_learning_pin_result(connection_factory, run_id: int, pin: dict[str, object], **fields) -> None:
    with connection_factory() as conn:
        _insert_learning_pin_result(conn, run_id, pin, **fields)


def _persist_learning_snapshot_and_result(
    connection_factory,
    run_id: int,
    pin: dict[str, object],
    period_start: date,
    period_end: date,
    metrics: dict[str, float | None],
    *,
    http_status: int,
    request_id: str | None,
    retry_attempts: int,
    daily_observations: list[dict[str, object]],
) -> None:
    """Commit period and daily snapshots plus their telemetry in one transaction."""
    with connection_factory() as conn:
        conn.execute(
            """INSERT INTO pin_analytics_snapshots
               (publication_id, pinterest_pin_id, period_start, period_end, metrics)
               VALUES (%s, %s, %s, %s, %s::jsonb)
               ON CONFLICT (pinterest_pin_id, period_start, period_end)
               DO UPDATE SET metrics = EXCLUDED.metrics, fetched_at = now()""",
            (
                pin["publication_id"], pin["pinterest_pin_id"],
                period_start, period_end, json.dumps(metrics),
            ),
        )
        for observation in daily_observations:
            conn.execute(
                """INSERT INTO pin_analytics_daily_observations
                   (run_id, publication_id, pinterest_pin_id, observation_date, data_status, metrics)
                   VALUES (%s, %s, %s, %s, %s, %s::jsonb)""",
                (
                    run_id, pin["publication_id"], pin["pinterest_pin_id"],
                    observation["observation_date"], observation["data_status"],
                    json.dumps(observation["metrics"]),
                ),
            )
        _insert_learning_pin_result(
            conn, run_id, pin, status="succeeded", http_status=http_status,
            request_id=request_id, retry_attempts=retry_attempts, snapshot_saved=True,
            daily_observations_saved=len(daily_observations),
        )


def _finish_learning_run(
    connection_factory,
    run_id: int,
    *,
    status: str,
    pins_selected: int,
    pins_checked: int,
    pins_succeeded: int,
    pins_failed: int,
    pins_deferred: int,
    snapshots_saved: int,
    failure_summary: dict[str, int],
    elapsed_ms: int,
    daily_observations_saved: int = 0,
) -> None:
    with connection_factory() as conn:
        conn.execute(
            """UPDATE learning_loop_runs SET
                 status = %s, completed_at = now(),
                 pins_selected = %s, pins_checked = %s, pins_succeeded = %s,
                 pins_failed = %s, pins_deferred = %s, snapshots_saved = %s,
                 daily_observations_saved = %s,
                 safe_error_summary = %s::jsonb, elapsed_ms = %s
               WHERE id = %s""",
            (
                status, pins_selected, pins_checked, pins_succeeded, pins_failed,
                pins_deferred, snapshots_saved, daily_observations_saved,
                json.dumps(failure_summary), elapsed_ms, run_id,
            ),
        )


def _fetch_pin_analytics_with_retries(
    client: httpx.Client,
    url: str,
    *,
    headers: dict[str, str],
    params: dict[str, str],
    deadline: float,
    secret: str | None = None,
) -> tuple[httpx.Response | None, int, dict[str, object] | None]:
    """Fetch one idempotent analytics GET with bounded retries and a shared run deadline."""
    retries = 0
    attempts_made = 0
    last_failure: dict[str, object] | None = None
    for attempt in range(1, PIN_ANALYTICS_MAX_ATTEMPTS + 1):
        remaining = deadline - time.monotonic()
        if remaining <= 0.25:
            if attempts_made == 0:
                return None, retries, {
                    "failure_stage": "run_budget", "safe_error_code": "run_budget_exhausted", "deferred": True,
                }
            return None, retries, {
                **(last_failure or {"failure_stage": "pinterest_request"}),
                "safe_error_code": "retry_budget_exhausted",
            }
        request_timeout = min(PIN_ANALYTICS_TIMEOUT_SECONDS, remaining)
        connect_timeout = min(PIN_ANALYTICS_CONNECT_TIMEOUT_SECONDS, request_timeout)
        response: httpx.Response | None = None
        attempts_made += 1
        try:
            response = client.get(
                url, headers=headers, params=params,
                timeout=httpx.Timeout(request_timeout, connect=connect_timeout),
            )
            status = int(response.status_code)
            if status != 429 and not 500 <= status <= 599:
                return response, retries, None
            last_failure = {
                "failure_stage": "pinterest_http_error",
                "safe_error_code": "provider_rate_limited" if status == 429 else "provider_server_error",
                "http_status": status,
                "request_id": _safe_provider_request_id(response, secret=secret),
            }
        except httpx.TimeoutException:
            last_failure = {"failure_stage": "pinterest_timeout", "safe_error_code": "provider_timeout"}
        except httpx.RequestError:
            last_failure = {"failure_stage": "pinterest_transport_error", "safe_error_code": "provider_transport_error"}

        if attempt >= PIN_ANALYTICS_MAX_ATTEMPTS:
            return response, retries, last_failure

        delay = retry_delay_seconds(
            response, attempt, max_retry_after=PIN_ANALYTICS_MAX_RETRY_AFTER_SECONDS
        )
        if delay is None:
            if response is not None and getattr(response, "headers", {}).get("retry-after") is not None:
                last_failure = {**(last_failure or {}), "safe_error_code": "retry_after_exceeds_budget"}
            else:
                last_failure = {**(last_failure or {}), "safe_error_code": "retry_budget_exhausted"}
            return response, retries, last_failure
        if time.monotonic() + delay + 0.25 >= deadline:
            last_failure = {**(last_failure or {}), "safe_error_code": "retry_budget_exhausted"}
            return response, retries, last_failure
        time.sleep(delay)
        retries += 1

    return None, retries, last_failure or {
        "failure_stage": "pinterest_request", "safe_error_code": "provider_request_failed",
    }


@router.post("/run", dependencies=[Depends(_require_api_key)])
def run_learning_loop(payload: LearningRequest) -> dict[str, object]:
    """Fetch real analytics, persist immutable run/Pin outcomes, and never fabricate ML."""
    from app.database import connection

    started = time.monotonic()
    deadline = started + LEARNING_LOOP_BUDGET_SECONDS
    today = _utc_today()
    start = today - timedelta(days=payload.period_days)
    try:
        run_id = _start_learning_run(connection, payload.account_id, start, today)
    except DatabaseConfigurationError:
        raise HTTPException(status_code=503, detail="DATABASE_URL is not configured correctly.") from None
    except Exception:
        raise HTTPException(status_code=503, detail="Learning Loop telemetry storage is unavailable.") from None

    def finish_failed_run(error_code: str) -> None:
        try:
            _finish_learning_run(
                connection, run_id, status="failed", pins_selected=0, pins_checked=0,
                pins_succeeded=0, pins_failed=0, pins_deferred=0, snapshots_saved=0,
                failure_summary={error_code: 1}, elapsed_ms=max(0, int((time.monotonic() - started) * 1000)),
            )
        except Exception:
            # Preserve the original safe API error; an unfinished run remains visible as status=running.
            pass

    try:
        credential = get_pinterest_credential(payload.account_id)
    except LookupError:
        finish_failed_run("pinterest_account_not_connected")
        raise HTTPException(status_code=409, detail="Pinterest account is not connected in Neon.") from None
    except InvalidTag:
        finish_failed_run("credential_decryption_failed")
        raise HTTPException(status_code=503, detail="Stored Pinterest credential failed authenticated decryption.") from None
    except TokenEncryptionConfigurationError:
        finish_failed_run("credential_encryption_misconfigured")
        raise HTTPException(status_code=503, detail="Pinterest token encryption is not configured correctly.") from None
    except DatabaseConfigurationError:
        finish_failed_run("credential_database_unavailable")
        raise HTTPException(status_code=503, detail="DATABASE_URL is not configured correctly.") from None
    except psycopg.Error:
        finish_failed_run("credential_database_query_failed")
        raise HTTPException(status_code=503, detail="Credential database query failed.") from None
    except Exception:
        finish_failed_run("credential_lookup_failed")
        raise HTTPException(status_code=503, detail="Stored Pinterest credential lookup failed.") from None

    try:
        with connection() as conn:
            pins = conn.execute(
                """SELECT id AS publication_id, product_id, content_version_id, pinterest_pin_id,
                          pinterest_created_at
                   FROM pin_publications
                   WHERE status = 'succeeded' AND pinterest_pin_id IS NOT NULL AND account_id = %s
                   ORDER BY updated_at DESC""",
                (payload.account_id,),
            ).fetchall()
    except Exception:
        finish_failed_run("published_pin_query_failed")
        raise HTTPException(status_code=503, detail="Could not read confirmed publication records.") from None

    pins_selected = len(pins)
    try:
        _set_learning_run_selection(connection, run_id, pins_selected)
    except Exception:
        finish_failed_run("run_selection_persistence_failed")
        raise HTTPException(status_code=503, detail="Learning Loop run telemetry could not record the selected Pins.") from None

    if not pins:
        try:
            _finish_learning_run(
                connection, run_id, status="empty", pins_selected=0, pins_checked=0,
                pins_succeeded=0, pins_failed=0, pins_deferred=0, snapshots_saved=0,
                failure_summary={}, elapsed_ms=max(0, int((time.monotonic() - started) * 1000)),
            )
        except Exception:
            raise HTTPException(status_code=503, detail="Learning Loop run telemetry could not be finalized.") from None
        return {
            "ok": True, "run_id": run_id, "pins_selected": 0, "pins_checked": 0,
            "pins_succeeded": 0, "pins_failed": 0, "pins_deferred": 0,
            "snapshots_saved": 0, "daily_observations_saved": 0,
            "insights": [], "period": {"start": start.isoformat(), "end": today.isoformat()},
            "failure_summary": {},
            "learning_status": "waiting_for_published_pins", "model_trained": False,
            "note": "No confirmed published Pins exist for this account; no metrics or training data were fabricated.",
        }

    results: list[dict[str, object]] = []
    pins_checked = pins_succeeded = pins_failed = pins_deferred = snapshots_saved = 0
    daily_observations_saved = 0
    telemetry_persistence_errors = 0
    with httpx.Client(timeout=httpx.Timeout(PIN_ANALYTICS_TIMEOUT_SECONDS, connect=PIN_ANALYTICS_CONNECT_TIMEOUT_SECONDS)) as client:
        for index, pin in enumerate(pins):
            if time.monotonic() >= deadline:
                for deferred_pin in pins[index:]:
                    deferred = {
                        "pin_id": deferred_pin["pinterest_pin_id"], "ok": False, "deferred": True,
                        "failure_stage": "run_budget", "safe_error_code": "run_budget_exhausted",
                    }
                    try:
                        _persist_learning_pin_result(
                            connection, run_id, deferred_pin, status="deferred",
                            failure_stage="run_budget", safe_error_code="run_budget_exhausted",
                        )
                    except Exception:
                        telemetry_persistence_errors += 1
                    results.append(deferred)
                    pins_deferred += 1
                break

            url = f"{settings.pinterest_api_base_url.rstrip('/')}/pins/{pin['pinterest_pin_id']}/analytics"
            response, retry_attempts, request_failure = _fetch_pin_analytics_with_retries(
                client, url,
                headers={"Authorization": f"Bearer {credential['access_token']}"},
                params={
                    "start_date": start.isoformat(), "end_date": today.isoformat(),
                    "metric_types": ",".join(METRICS),
                },
                deadline=deadline,
                secret=credential["access_token"],
            )

            if request_failure and request_failure.get("deferred"):
                for deferred_pin in pins[index:]:
                    deferred = {
                        "pin_id": deferred_pin["pinterest_pin_id"], "ok": False, "deferred": True,
                        "failure_stage": "run_budget", "safe_error_code": "run_budget_exhausted",
                    }
                    try:
                        _persist_learning_pin_result(
                            connection, run_id, deferred_pin, status="deferred",
                            failure_stage="run_budget", safe_error_code="run_budget_exhausted",
                        )
                    except Exception:
                        telemetry_persistence_errors += 1
                    results.append(deferred)
                    pins_deferred += 1
                break

            failure: dict[str, object] | None = request_failure
            metrics: dict[str, float | None] | None = None
            if failure is None and response is not None and not response.is_success:
                failure = {
                    "failure_stage": "pinterest_http_error",
                    "safe_error_code": "provider_http_error",
                    "http_status": int(response.status_code),
                    "request_id": _safe_provider_request_id(response, secret=credential["access_token"]),
                }
            if failure is None and response is not None:
                try:
                    body = response.json()
                    if not isinstance(body, dict):
                        raise ValueError("Pinterest analytics response has an unexpected shape")
                    raw = body.get("all", body)
                    if not isinstance(raw, dict):
                        raise ValueError("Pinterest analytics response has an unexpected shape")
                    metrics = _extract_metrics(raw)
                    daily_observations = _extract_daily_observations(raw)
                    if any(
                        item["observation_date"] < start or item["observation_date"] > today
                        for item in daily_observations
                    ):
                        raise ValueError("Pinterest daily metric date is outside the requested UTC period")
                except Exception:
                    failure = {
                        "failure_stage": "analytics_payload",
                        "safe_error_code": "malformed_analytics_payload",
                        "http_status": int(response.status_code),
                        "request_id": _safe_provider_request_id(response, secret=credential["access_token"]),
                    }

            if failure is None and metrics is not None and response is not None:
                try:
                    _persist_learning_snapshot_and_result(
                        connection, run_id, pin, start, today, metrics,
                        http_status=int(response.status_code),
                        request_id=_safe_provider_request_id(response, secret=credential["access_token"]),
                        retry_attempts=retry_attempts,
                        daily_observations=daily_observations,
                    )
                    impressions = metrics["impression"]
                    outbound = metrics["outbound_click"]
                    results.append({
                        "pin_id": pin["pinterest_pin_id"], "ok": True, "metrics": metrics,
                        "daily_observations_saved": len(daily_observations),
                        "outbound_click_rate": (
                            round(outbound / impressions, 4)
                            if impressions is not None and impressions > 0 and outbound is not None else None
                        ),
                    })
                    pins_checked += 1
                    pins_succeeded += 1
                    snapshots_saved += 1
                    daily_observations_saved += len(daily_observations)
                    continue
                except Exception:
                    failure = {
                        "failure_stage": "database_persistence",
                        "safe_error_code": "analytics_snapshot_persistence_failed",
                        "http_status": int(response.status_code),
                        "request_id": _safe_provider_request_id(response, secret=credential["access_token"]),
                    }

            failure = failure or {
                "failure_stage": "pinterest_request", "safe_error_code": "provider_request_failed",
            }
            result = {
                "pin_id": pin["pinterest_pin_id"], "ok": False,
                "failure_stage": failure["failure_stage"],
                "safe_error_code": failure["safe_error_code"],
                "retry_attempts": retry_attempts,
            }
            if failure.get("http_status") is not None:
                result["http_status"] = failure["http_status"]
            if failure.get("request_id") is not None:
                result["provider_request_id"] = failure["request_id"]
            try:
                _persist_learning_pin_result(
                    connection, run_id, pin, status="failed",
                    failure_stage=str(failure["failure_stage"]),
                    http_status=failure.get("http_status"),
                    request_id=failure.get("request_id"),
                    safe_error_code=str(failure["safe_error_code"]),
                    retry_attempts=retry_attempts,
                )
            except Exception:
                telemetry_persistence_errors += 1
            results.append(result)
            pins_checked += 1
            pins_failed += 1

    successful = [item for item in results if item.get("ok")]

    def aggregate(metric: str) -> float | None:
        values = [item["metrics"][metric] for item in successful]
        return sum(values) if values and all(value is not None for value in values) else None

    total_impressions = aggregate("impression")
    total_saves = aggregate("save")
    total_outbound = aggregate("outbound_click")
    failure_summary = dict(Counter(
        str(item["safe_error_code"]) for item in results if item.get("safe_error_code")
    ))
    if telemetry_persistence_errors:
        failure_summary["telemetry_result_persistence_failed"] = telemetry_persistence_errors
    if pins_failed == 0 and pins_deferred == 0:
        run_status = "succeeded"
        learning_status = "analytics_ingested_descriptive_evaluation_only"
    elif pins_succeeded > 0:
        run_status = "partial"
        learning_status = "analytics_partial_failure"
    elif pins_deferred > 0 and pins_failed == 0:
        run_status = "incomplete"
        learning_status = "analytics_incomplete_budget_exhausted"
    else:
        run_status = "failed"
        learning_status = "analytics_unavailable"

    try:
        _finish_learning_run(
            connection, run_id, status=run_status, pins_selected=pins_selected,
            pins_checked=pins_checked, pins_succeeded=pins_succeeded, pins_failed=pins_failed,
            pins_deferred=pins_deferred, snapshots_saved=snapshots_saved,
            daily_observations_saved=daily_observations_saved,
            failure_summary=failure_summary,
            elapsed_ms=max(0, int((time.monotonic() - started) * 1000)),
        )
    except Exception:
        raise HTTPException(status_code=503, detail="Learning Loop run telemetry could not be finalized.") from None

    return {
        "ok": pins_failed == 0 and pins_deferred == 0,
        "run_id": run_id,
        "pins_selected": pins_selected,
        "pins_checked": pins_checked,
        "pins_succeeded": pins_succeeded,
        "pins_failed": pins_failed,
        "pins_deferred": pins_deferred,
        "snapshots_saved": snapshots_saved,
        "daily_observations_saved": daily_observations_saved,
        "period": {"start": start.isoformat(), "end": today.isoformat()},
        "aggregate_metrics": {
            "impressions": total_impressions, "saves": total_saves,
            "outbound_clicks": total_outbound,
            "save_rate": round(total_saves / total_impressions, 4) if total_impressions and total_saves is not None else None,
            "outbound_click_rate": round(total_outbound / total_impressions, 4) if total_impressions and total_outbound is not None else None,
        },
        "failure_summary": failure_summary,
        "pin_results": results,
        "learning_status": learning_status,
        "model_trained": False,
        "note": "Uses live Pinterest API responses only. Predictive ML remains deferred until sufficient longitudinal data is available.",
    }
