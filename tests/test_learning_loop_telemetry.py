from __future__ import annotations

from contextlib import contextmanager
import json

import httpx
import pytest

from app import database, learning
from app.config import settings


TOKEN = "learning-loop-secret-token"
PINS = [
    {"publication_id": 71, "product_id": 2, "content_version_id": 3, "pinterest_pin_id": "pin-71"},
]


class Result:
    def __init__(self, row=None, rows=None):
        self.row = row
        self.rows = rows or []

    def fetchone(self):
        return self.row

    def fetchall(self):
        return self.rows


class FakeDatabase:
    def __init__(self, pins=None, *, fail_snapshot=False):
        self.pins = PINS if pins is None else pins
        self.fail_snapshot = fail_snapshot
        self.statements = []

    @contextmanager
    def connection(self):
        yield self

    def execute(self, query, params=None):
        self.statements.append((query, params))
        if "INSERT INTO learning_loop_runs" in query:
            return Result({"id": 901})
        if "SELECT p.id AS publication_id" in query:
            return Result(rows=self.pins)
        if "INSERT INTO pin_analytics_snapshots" in query:
            if self.fail_snapshot:
                raise RuntimeError("database write failed; do not expose token " + TOKEN)
        return Result()


class Response:
    def __init__(self, status=200, body=None, headers=None):
        self.status_code = status
        self.is_success = 200 <= status < 300
        self._body = {"summary_metrics": {
            "IMPRESSION": 100, "SAVE": 8, "PIN_CLICK": 20, "OUTBOUND_CLICK": 5,
        }} if body is None else body
        self.headers = headers or {}

    def json(self):
        if isinstance(self._body, Exception):
            raise self._body
        return self._body


class FakeClient:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def get(self, url, *, headers, params, timeout=None):
        self.calls.append((url, headers, params))
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


def _run(monkeypatch, responses, *, pins=None, fail_snapshot=False):
    db = FakeDatabase(pins, fail_snapshot=fail_snapshot)
    client = FakeClient(responses)
    monkeypatch.setattr(database, "connection", db.connection)
    monkeypatch.setattr(learning, "get_pinterest_credential", lambda _account: {"access_token": TOKEN})
    monkeypatch.setattr(settings, "pinterest_api_base_url", "https://api.pinterest.com/v5")
    monkeypatch.setattr(learning.httpx, "Client", lambda *args, **kwargs: client)
    return learning.run_learning_loop(learning.LearningRequest(account_id="pinterest:test-account")), db, client


def _pin_result_rows(db):
    return [params for query, params in db.statements if "INSERT INTO learning_loop_pin_results" in query]


def test_success_persists_run_and_per_pin_telemetry(monkeypatch):
    result, db, client = _run(monkeypatch, [Response(headers={"x-request-id": "req-safe-71"})])

    assert result["run_id"] == 901
    assert result["pins_selected"] == 1
    assert result["pins_checked"] == 1
    assert result["pins_succeeded"] == 1
    assert result["pins_failed"] == 0
    assert result["snapshots_saved"] == 1
    assert result["ok"] is True
    assert len(client.calls) == 1
    assert any("INSERT INTO learning_loop_runs" in query for query, _ in db.statements)
    assert any("INSERT INTO pin_analytics_snapshots" in query for query, _ in db.statements)
    assert len(_pin_result_rows(db)) == 1
    assert "req-safe-71" in str(_pin_result_rows(db))
    assert TOKEN not in str(db.statements)
    assert TOKEN not in json.dumps(result)


def test_http_429_honors_retry_after_then_succeeds(monkeypatch):
    sleeps = []
    monkeypatch.setattr(learning.time, "sleep", sleeps.append)
    result, db, client = _run(
        monkeypatch,
        [Response(429, {"error": TOKEN}, {"retry-after": "3"}), Response(headers={"x-request-id": "req-after-retry"})],
    )

    assert len(client.calls) == 2
    assert sleeps == [3.0]
    assert result["ok"] is True
    assert result["pins_succeeded"] == 1
    assert _pin_result_rows(db)[0][8] == 1
    assert TOKEN not in str(db.statements)


def test_repeated_5xx_is_bounded_and_records_safe_provider_failure(monkeypatch):
    monkeypatch.setattr(learning.time, "sleep", lambda _seconds: None)
    result, db, client = _run(
        monkeypatch,
        [Response(503, {"error": TOKEN}, {"x-request-id": "req-503"}) for _ in range(3)],
    )

    assert len(client.calls) == 3
    assert result["ok"] is False
    assert result["pins_checked"] == 1
    assert result["pins_succeeded"] == 0
    assert result["pins_failed"] == 1
    assert result["snapshots_saved"] == 0
    assert result["pin_results"][0]["failure_stage"] == "pinterest_http_error"
    assert result["pin_results"][0]["http_status"] == 503
    assert TOKEN not in str(db.statements)
    assert TOKEN not in json.dumps(result)


@pytest.mark.parametrize("error", [httpx.ReadTimeout("timeout"), httpx.ConnectError("transport")])
def test_timeout_and_transport_errors_use_bounded_retries(monkeypatch, error):
    monkeypatch.setattr(learning.time, "sleep", lambda _seconds: None)
    result, db, client = _run(monkeypatch, [error, error, error])

    assert len(client.calls) == 3
    assert result["ok"] is False
    assert result["pins_failed"] == 1
    assert _pin_result_rows(db)
    assert TOKEN not in str(db.statements)


def test_malformed_analytics_payload_is_recorded_without_snapshot(monkeypatch):
    result, db, _client = _run(monkeypatch, [Response(body=ValueError("malformed payload"))])

    assert result["ok"] is False
    assert result["pins_failed"] == 1
    assert result["snapshots_saved"] == 0
    assert result["pin_results"][0]["failure_stage"] == "analytics_payload"
    assert not any("INSERT INTO pin_analytics_snapshots" in query for query, _ in db.statements)


def test_database_persistence_failure_is_recorded_without_refetching_pin(monkeypatch):
    result, db, client = _run(monkeypatch, [Response()], fail_snapshot=True)

    assert len(client.calls) == 1
    assert result["ok"] is False
    assert result["pins_failed"] == 1
    assert result["snapshots_saved"] == 0
    assert result["pin_results"][0]["failure_stage"] == "database_persistence"
    assert len(_pin_result_rows(db)) == 1
    assert TOKEN not in str(db.statements)


def test_partial_success_keeps_successful_metrics_and_reports_failure_counts(monkeypatch):
    pins = [
        {"publication_id": 71, "product_id": 2, "content_version_id": 3, "pinterest_pin_id": "pin-71"},
        {"publication_id": 72, "product_id": 2, "content_version_id": 4, "pinterest_pin_id": "pin-72"},
    ]
    result, db, _client = _run(monkeypatch, [Response(), Response(400, {"error": TOKEN})], pins=pins)

    assert result["ok"] is False
    assert result["pins_selected"] == 2
    assert result["pins_checked"] == 2
    assert result["pins_succeeded"] == 1
    assert result["pins_failed"] == 1
    assert result["snapshots_saved"] == 1
    assert result["learning_status"] == "analytics_partial_failure"
    assert len(_pin_result_rows(db)) == 2
    assert TOKEN not in str(db.statements)


def test_empty_account_still_persists_completed_run(monkeypatch):
    result, db, client = _run(monkeypatch, [], pins=[])

    assert client.calls == []
    assert result["run_id"] == 901
    assert result["pins_selected"] == 0
    assert result["pins_checked"] == 0
    assert result["pins_failed"] == 0
    assert result["learning_status"] == "waiting_for_published_pins"
    assert any("UPDATE learning_loop_runs" in query for query, _ in db.statements)


def test_http_429_with_retry_after_beyond_cap_is_not_retried(monkeypatch):
    sleeps = []
    monkeypatch.setattr(learning.time, "sleep", sleeps.append)
    result, db, client = _run(monkeypatch, [Response(429, {"error": TOKEN}, {"retry-after": "30"})])

    assert len(client.calls) == 1
    assert sleeps == []
    assert result["ok"] is False
    assert result["pin_results"][0]["safe_error_code"] == "retry_after_exceeds_budget"
    assert TOKEN not in str(db.statements)


def test_run_budget_defers_unattempted_pins_with_durable_status(monkeypatch):
    pins = [
        {"publication_id": 71, "product_id": 2, "content_version_id": 3, "pinterest_pin_id": "pin-71"},
        {"publication_id": 72, "product_id": 2, "content_version_id": 4, "pinterest_pin_id": "pin-72"},
    ]
    monkeypatch.setattr(learning, "LEARNING_LOOP_BUDGET_SECONDS", 0.0)
    result, db, client = _run(monkeypatch, [], pins=pins)

    assert client.calls == []
    assert result["ok"] is False
    assert result["pins_selected"] == 2
    assert result["pins_checked"] == 0
    assert result["pins_succeeded"] == 0
    assert result["pins_failed"] == 0
    assert result["pins_deferred"] == 2
    assert result["learning_status"] == "analytics_incomplete_budget_exhausted"
    assert len(_pin_result_rows(db)) == 2


def test_provider_request_id_containing_access_token_is_redacted(monkeypatch):
    result, db, _client = _run(monkeypatch, [Response(400, {"error": "bad request"}, {"x-request-id": TOKEN})])

    assert result["ok"] is False
    assert _pin_result_rows(db)[0][6] is None
    assert TOKEN not in str(db.statements)


def test_non_object_analytics_payload_is_not_treated_as_all_unknown_metrics(monkeypatch):
    result, db, _client = _run(monkeypatch, [Response(body=[{"unexpected": "shape"}])])

    assert result["ok"] is False
    assert result["pins_failed"] == 1
    assert result["snapshots_saved"] == 0
    assert result["pin_results"][0]["safe_error_code"] == "malformed_analytics_payload"
    assert not any("INSERT INTO pin_analytics_snapshots" in query for query, _ in db.statements)


def test_retry_that_cannot_fit_remaining_run_budget_is_failure_not_deferred(monkeypatch):
    monkeypatch.setattr(learning, "LEARNING_LOOP_BUDGET_SECONDS", 0.5)
    monkeypatch.setattr(learning.time, "monotonic", lambda: 0.0)
    monkeypatch.setattr(learning, "retry_delay_seconds", lambda *_args, **_kwargs: 1.0)
    monkeypatch.setattr(learning.time, "sleep", lambda _seconds: None)
    result, db, client = _run(monkeypatch, [Response(503, {"error": "temporary"})])

    assert len(client.calls) == 1
    assert result["pins_failed"] == 1
    assert result["pins_deferred"] == 0
    assert result["pin_results"][0]["safe_error_code"] == "retry_budget_exhausted"
    assert _pin_result_rows(db)[0][3] == "failed"
