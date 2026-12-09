"""The canonical publisher validates all text before ledger reservation or network I/O."""

import pytest
from fastapi import HTTPException

from app.publishing_gateway import publish_pin


def test_canonical_gateway_rejects_oversized_text_before_reserving_or_posting(monkeypatch):
    import app.database as database
    import app.publishing_gateway as gateway

    monkeypatch.setattr(database, "begin_publish_attempt", lambda **kwargs: pytest.fail("ledger must not be reserved"))
    monkeypatch.setattr(gateway.httpx, "Client", lambda **kwargs: pytest.fail("Pinterest must not be called"))
    with pytest.raises(HTTPException) as error:
        publish_pin(
            product_id=1, content_version_id=1, board_id="board-1",
            account_id="pinterest:account-1", access_token="test-token",
            title="Valid title", description="x" * 801, alt_text="Valid alt",
            media_source={"source_type": "image_url", "url": "https://example.test/image.png"},
            destination_url="https://example.test/item",
        )
    assert error.value.status_code == 422
    assert "800-character API limit" in error.value.detail


def test_canonical_gateway_rejects_missing_account_before_reserving(monkeypatch):
    import app.database as database
    monkeypatch.setattr(database, "begin_publish_attempt", lambda **kwargs: pytest.fail("ledger must not be reserved"))
    with pytest.raises(HTTPException) as error:
        publish_pin(
            product_id=1, content_version_id=1, board_id="board-1",
            account_id=None, access_token="test-token",
            title="Valid title", description="Valid description", alt_text="Valid alt",
            media_source={"source_type": "image_url", "url": "https://example.test/image.png"},
            destination_url="https://example.test/item",
        )
    assert error.value.status_code == 422


def test_provider_created_at_parser_requires_timezone_and_normalizes_to_utc():
    from datetime import datetime, timezone
    from app.publishing_gateway import _parse_pinterest_created_at

    assert _parse_pinterest_created_at("2026-12-09T12:34:56Z") == datetime(2026, 12, 9, 12, 34, 56, tzinfo=timezone.utc)
    assert _parse_pinterest_created_at("2026-12-09T14:34:56+02:00") == datetime(2026, 12, 9, 12, 34, 56, tzinfo=timezone.utc)
    assert _parse_pinterest_created_at("2026-12-09T12:34:56") is None
    assert _parse_pinterest_created_at("not-a-timestamp") is None


def test_canonical_gateway_persists_provider_pin_creation_timestamp(monkeypatch):
    from datetime import datetime, timezone
    import app.database as database
    import app.publishing_gateway as gateway

    captured = {}
    monkeypatch.setattr(database, "begin_publish_attempt", lambda **kwargs: {"id": 77, "blocked": False})

    def finish(publication_id, **kwargs):
        captured.update(kwargs)
        return {"id": publication_id, "pinterest_pin_id": kwargs["pinterest_pin_id"], "http_status": kwargs["http_status"]}

    monkeypatch.setattr(database, "finish_publish_attempt", finish)

    class Response:
        status_code = 201
        is_success = True
        content = b"{\"id\":\"pin-created\"}"
        def json(self): return {"id": "pin-created", "created_at": "2026-12-09T12:34:56Z"}

    class Client:
        def __init__(self, *args, **kwargs): pass
        def __enter__(self): return self
        def __exit__(self, *_args): return False
        def post(self, *args, **kwargs): return Response()

    monkeypatch.setattr(gateway.httpx, "Client", Client)
    result = publish_pin(
        product_id=1, content_version_id=2, board_id="board-1",
        account_id="pinterest:account-1", access_token="test-token",
        title="Title", description="Description", alt_text="Alt text",
        media_source={"source_type": "image_url", "url": "https://example.test/image.png"},
        destination_url="https://example.test/item",
    )

    assert result["pin_id"] == "pin-created"
    assert captured["pinterest_created_at"] == datetime(2026, 12, 9, 12, 34, 56, tzinfo=timezone.utc)


def test_gateway_reads_pin_detail_when_create_response_omits_provider_timestamp(monkeypatch):
    from datetime import datetime, timezone
    import app.database as database
    import app.publishing_gateway as gateway

    captured = {}
    monkeypatch.setattr(database, "begin_publish_attempt", lambda **kwargs: {"id": 78, "blocked": False})

    def finish(publication_id, **kwargs):
        captured.update(kwargs)
        return {"id": publication_id, "pinterest_pin_id": kwargs["pinterest_pin_id"], "http_status": kwargs["http_status"]}

    monkeypatch.setattr(database, "finish_publish_attempt", finish)

    class Response:
        def __init__(self, body, status=200):
            self.status_code = status
            self.is_success = True
            self.content = b"{}"
            self._body = body
        def json(self): return self._body

    class Client:
        def __init__(self, *args, **kwargs): pass
        def __enter__(self): return self
        def __exit__(self, *_args): return False
        def post(self, *args, **kwargs): return Response({"id": "pin-no-created-at"}, 201)
        def get(self, url, *, headers):
            assert url.endswith("/pins/pin-no-created-at")
            assert headers["Authorization"] == "Bearer test-token"
            return Response({"id": "pin-no-created-at", "created_at": "2026-12-09T12:34:56Z"})

    monkeypatch.setattr(gateway.httpx, "Client", Client)
    publish_pin(
        product_id=1, content_version_id=2, board_id="board-1",
        account_id="pinterest:account-1", access_token="test-token",
        title="Title", description="Description", alt_text="Alt text",
        media_source={"source_type": "image_url", "url": "https://example.test/image.png"},
        destination_url="https://example.test/item",
    )

    assert captured["pinterest_created_at"] == datetime(2026, 12, 9, 12, 34, 56, tzinfo=timezone.utc)
