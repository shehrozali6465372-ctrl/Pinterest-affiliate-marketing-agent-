from app import database, learning
from app.config import settings


def test_learning_loop_filters_published_pins_by_account(monkeypatch):
    monkeypatch.setattr(learning, "get_pinterest_credential", lambda account_id: {"access_token": "private-token"})

    class FakeConnection:
        def __enter__(self): return self
        def __exit__(self, *_args): return False
        def execute(self, query, params=None):
            if "INSERT INTO learning_loop_runs" in query:
                return type("Result", (), {"fetchone": lambda self: {"id": 101}})()
            if "SELECT id AS publication_id" in query:
                assert "status = 'succeeded'" in query
                assert "account_id = %s" in query
                assert params == ("pinterest:account-a",)
                return type("Result", (), {"fetchall": lambda self: []})()
            return type("Result", (), {})()

    monkeypatch.setattr(database, "connection", lambda: FakeConnection())
    result = learning.run_learning_loop(learning.LearningRequest(account_id="pinterest:account-a"))
    assert result["run_id"] == 101
    assert result["pins_checked"] == 0
    assert result["model_trained"] is False
    assert result["learning_status"] == "waiting_for_published_pins"


def test_learning_loop_parses_documented_pinterest_summary_metrics(monkeypatch):
    monkeypatch.setattr(settings, "pinterest_api_base_url", "https://api.pinterest.com/v5")
    monkeypatch.setattr(learning, "get_pinterest_credential", lambda account_id: {"access_token": "private-token"})
    writes = []

    class FakeConnection:
        def __enter__(self): return self
        def __exit__(self, *_args): return False
        def execute(self, query, params=None):
            if "INSERT INTO learning_loop_runs" in query:
                return type("Result", (), {"fetchone": lambda self: {"id": 102}})()
            if "SELECT id AS publication_id" in query:
                assert "account_id = %s" in query
                assert params == ("pinterest:account-a",)
                return type("Result", (), {"fetchall": lambda self: [{
                    "publication_id": 7, "product_id": 2, "content_version_id": 3,
                    "pinterest_pin_id": "pin-123",
                }]})()
            writes.append((query, params))
            return type("Result", (), {})()

    class FakeResponse:
        is_success = True
        status_code = 200
        def json(self):
            return {
                "IMPRESSION": {"summary_metrics": {"impression": 100}},
                "SAVE": {"summary_metrics": {"save": 8}},
                "PIN_CLICK": {"summary_metrics": {"pin_click": 20}},
                "OUTBOUND_CLICK": {"summary_metrics": {"outbound_click": 5}},
            }

    class FakeClient:
        def __init__(self, *args, **kwargs): pass
        def __enter__(self): return self
        def __exit__(self, *_args): return False
        def get(self, url, *, headers, params, timeout=None):
            assert url.endswith("/pins/pin-123/analytics")
            assert headers["Authorization"] == "Bearer private-token"
            assert params["metric_types"] == "IMPRESSION,SAVE,PIN_CLICK,OUTBOUND_CLICK"
            return FakeResponse()

    monkeypatch.setattr(database, "connection", lambda: FakeConnection())
    monkeypatch.setattr(learning.httpx, "Client", FakeClient)
    result = learning.run_learning_loop(learning.LearningRequest(account_id="pinterest:account-a"))
    assert result["ok"] is True
    assert result["snapshots_saved"] == 1
    assert result["aggregate_metrics"]["impressions"] == 100
    assert result["aggregate_metrics"]["saves"] == 8
    assert result["aggregate_metrics"]["outbound_clicks"] == 5
    assert result["pin_results"][0]["outbound_click_rate"] == 0.05
    snapshot_writes = [(query, params) for query, params in writes if "INSERT INTO pin_analytics_snapshots" in query]
    assert len(snapshot_writes) == 1
    assert result["run_id"] == 102
    assert result["model_trained"] is False


def test_missing_requested_metric_is_persisted_as_unknown(monkeypatch):
    monkeypatch.setattr(settings, "pinterest_api_base_url", "https://api.pinterest.com/v5")
    monkeypatch.setattr(learning, "get_pinterest_credential", lambda account_id: {"access_token": "unit-test"})
    writes = []

    class Conn:
        def __enter__(self): return self
        def __exit__(self, *_args): return False
        def execute(self, query, params=None):
            if "INSERT INTO learning_loop_runs" in query:
                return type("Result", (), {"fetchone": lambda self: {"id": 103}})()
            if "SELECT id AS publication_id" in query:
                return type("Rows", (), {"fetchall": lambda self: [{
                    "publication_id": 7, "product_id": 2, "content_version_id": 3,
                    "pinterest_pin_id": "pin-incomplete",
                }]})()
            writes.append((query, params))
            return type("Result", (), {})()

    class Response:
        is_success = True
        status_code = 200
        def json(self): return {"IMPRESSION": {"summary_metrics": {"impression": 100}}}

    class Client:
        def __init__(self, *args, **kwargs): pass
        def __enter__(self): return self
        def __exit__(self, *_args): return False
        def get(self, *args, **kwargs): return Response()

    monkeypatch.setattr(database, "connection", lambda: Conn())
    monkeypatch.setattr(learning.httpx, "Client", Client)
    result = learning.run_learning_loop(learning.LearningRequest(account_id="pinterest:account-a"))
    assert result["ok"] is True
    assert result["snapshots_saved"] == 1
    assert result["pin_results"][0]["ok"] is True
    assert result["pin_results"][0]["metrics"]["impression"] == 100
    assert result["pin_results"][0]["metrics"]["save"] is None
    assert result["pin_results"][0]["metrics"]["outbound_click"] is None
    assert result["aggregate_metrics"]["saves"] is None
    assert result["aggregate_metrics"]["outbound_clicks"] is None
    assert "private-token" not in str(result)
    snapshot_writes = [(query, params) for query, params in writes if "INSERT INTO pin_analytics_snapshots" in query]
    assert len(snapshot_writes) == 1
    assert '"save": null' in snapshot_writes[0][1][4]


def test_learning_loop_parses_top_level_summary_metrics_and_keeps_omitted_metrics_unknown(monkeypatch):
    monkeypatch.setattr(settings, "pinterest_api_base_url", "https://api.pinterest.com/v5")
    monkeypatch.setattr(learning, "get_pinterest_credential", lambda account_id: {"access_token": "test-only"})
    writes = []

    class Conn:
        def __enter__(self): return self
        def __exit__(self, *_args): return False
        def execute(self, query, params=None):
            if "INSERT INTO learning_loop_runs" in query:
                return type("Result", (), {"fetchone": lambda self: {"id": 104}})()
            if "SELECT id AS publication_id" in query:
                return type("Rows", (), {"fetchall": lambda self: [{
                    "publication_id": 8, "product_id": 2, "content_version_id": 3,
                    "pinterest_pin_id": "pin-summary-root",
                }]})()
            writes.append((query, params))
            return type("Result", (), {})()

    class Response:
        is_success = True
        status_code = 200
        def json(self):
            return {"all": {"summary_metrics": {
                "IMPRESSION": 120, "SAVE": 9, "PIN_CLICK": 22,
                # OUTBOUND_CLICK omitted by Pinterest when no data is returned.
            }, "daily_metrics": []}}

    class Client:
        def __init__(self, *args, **kwargs): pass
        def __enter__(self): return self
        def __exit__(self, *_args): return False
        def get(self, *args, **kwargs): return Response()

    monkeypatch.setattr(database, "connection", lambda: Conn())
    monkeypatch.setattr(learning.httpx, "Client", Client)
    result = learning.run_learning_loop(learning.LearningRequest(account_id="pinterest:account-a"))
    assert result["ok"] is True
    assert result["snapshots_saved"] == 1
    assert result["aggregate_metrics"]["impressions"] == 120
    assert result["aggregate_metrics"]["saves"] == 9
    assert result["pin_results"][0]["metrics"]["outbound_click"] is None
    assert result["aggregate_metrics"]["outbound_clicks"] is None
    snapshot_writes = [(query, params) for query, params in writes if "INSERT INTO pin_analytics_snapshots" in query]
    assert len(snapshot_writes) == 1
    assert '"outbound_click": null' in snapshot_writes[0][1][4]


def test_extracts_utc_daily_observations_and_preserves_unknown_statuses():
    observations = learning._extract_daily_observations({
        "daily_metrics": [
            {
                "date": "2026-12-01",
                "data_status": "READY",
                "metrics": {"IMPRESSION": 120, "SAVE": 9, "OUTBOUND_CLICK": 3},
            },
            {
                "date": "2026-12-02",
                "data_status": "FUTURE_PROVIDER_STATUS",
                "metrics": {"IMPRESSION": 0, "PIN_CLICK": 4},
            },
        ]
    })

    assert observations == [
        {
            "observation_date": __import__("datetime").date(2026, 12, 1),
            "data_status": "READY",
            "metrics": {"impression": 120.0, "save": 9.0, "pin_click": None, "outbound_click": 3.0},
        },
        {
            "observation_date": __import__("datetime").date(2026, 12, 2),
            "data_status": "FUTURE_PROVIDER_STATUS",
            "metrics": {"impression": 0.0, "save": None, "pin_click": 4.0, "outbound_click": None},
        },
    ]


def test_daily_observations_reject_duplicate_dates_and_malformed_values():
    import pytest

    duplicate = {"daily_metrics": [
        {"date": "2026-12-01", "data_status": "READY", "metrics": {"IMPRESSION": 1}},
        {"date": "2026-12-01", "data_status": "READY", "metrics": {"IMPRESSION": 2}},
    ]}
    with pytest.raises(ValueError, match="duplicate daily metric date"):
        learning._extract_daily_observations(duplicate)

    malformed = {"daily_metrics": [
        {"date": "2026-12-01", "data_status": "READY", "metrics": {"IMPRESSION": "not-a-number"}},
    ]}
    with pytest.raises(ValueError, match="invalid"):
        learning._extract_daily_observations(malformed)


def test_missing_daily_metrics_is_not_fabricated_as_observations():
    assert learning._extract_daily_observations({"summary_metrics": {"IMPRESSION": 1}}) == []


def test_learning_loop_persists_daily_observations_with_the_period_snapshot(monkeypatch):
    import json
    from datetime import date

    monkeypatch.setattr(settings, "pinterest_api_base_url", "https://api.pinterest.com/v5")
    monkeypatch.setattr(learning, "_utc_today", lambda: date(2026, 12, 9))
    monkeypatch.setattr(learning, "get_pinterest_credential", lambda account_id: {"access_token": "private-token"})
    writes = []

    class Connection:
        def __enter__(self): return self
        def __exit__(self, *_args): return False
        def execute(self, query, params=None):
            if "INSERT INTO learning_loop_runs" in query:
                return type("Result", (), {"fetchone": lambda self: {"id": 109}})()
            if "SELECT id AS publication_id" in query:
                assert "pinterest_created_at" in query
                return type("Rows", (), {"fetchall": lambda self: [{
                    "publication_id": 17, "product_id": 2, "content_version_id": 3,
                    "pinterest_pin_id": "pin-daily", "pinterest_created_at": None,
                }]})()
            writes.append((query, params))
            return type("Result", (), {})()

    class Response:
        is_success = True
        status_code = 200
        def json(self):
            return {"all": {
                "summary_metrics": {"IMPRESSION": 10, "SAVE": 2, "PIN_CLICK": 3, "OUTBOUND_CLICK": 1},
                "daily_metrics": [{
                    "date": "2026-12-08", "data_status": "READY",
                    "metrics": {"IMPRESSION": 10, "SAVE": 2, "PIN_CLICK": 3, "OUTBOUND_CLICK": 1},
                }],
            }}

    class Client:
        def __init__(self, *args, **kwargs): pass
        def __enter__(self): return self
        def __exit__(self, *_args): return False
        def get(self, *args, **kwargs): return Response()

    monkeypatch.setattr(database, "connection", lambda: Connection())
    monkeypatch.setattr(learning.httpx, "Client", Client)
    result = learning.run_learning_loop(learning.LearningRequest(account_id="pinterest:account-a"))

    daily_writes = [(query, params) for query, params in writes if "INSERT INTO pin_analytics_daily_observations" in query]
    assert len(daily_writes) == 1
    assert daily_writes[0][1][:5] == (109, 17, "pin-daily", date(2026, 12, 8), "READY")
    assert json.loads(daily_writes[0][1][5]) == {
        "impression": 10.0, "save": 2.0, "pin_click": 3.0, "outbound_click": 1.0,
    }
    assert result["daily_observations_saved"] == 1
    assert result["model_trained"] is False


def test_daily_observations_merge_metric_keyed_provider_response_by_utc_date():
    observations = learning._extract_daily_observations({
        "IMPRESSION": {"daily_metrics": [{
            "date": "2026-12-01", "data_status": "READY", "metrics": {"IMPRESSION": 12},
        }]},
        "OUTBOUND_CLICK": {"daily_metrics": [{
            "date": "2026-12-01", "data_status": "READY", "metrics": {"OUTBOUND_CLICK": 2},
        }]},
    })

    assert len(observations) == 1
    assert observations[0]["metrics"]["impression"] == 12.0
    assert observations[0]["metrics"]["outbound_click"] == 2.0


def test_daily_observations_reject_conflicting_statuses_across_metric_groups():
    import pytest

    with pytest.raises(ValueError, match="conflicting daily metric data_status"):
        learning._extract_daily_observations({
            "IMPRESSION": {"daily_metrics": [{
                "date": "2026-12-01", "data_status": "READY", "metrics": {"IMPRESSION": 12},
            }]},
            "OUTBOUND_CLICK": {"daily_metrics": [{
                "date": "2026-12-01", "data_status": "PROCESSING", "metrics": {"OUTBOUND_CLICK": 2},
            }]},
        })
