"""Expired schedules release the active-account slot without mutating queued jobs."""
from __future__ import annotations

import os
import uuid
from datetime import timedelta

import pytest

from app import database

TEST_DATABASE_URL = os.getenv("TEST_DATABASE_URL")


@pytest.mark.skipif(
    not TEST_DATABASE_URL,
    reason="TEST_DATABASE_URL is reserved for an isolated disposable PostgreSQL database",
)
def test_expired_schedule_releases_account_slot_and_preserves_queued_jobs(monkeypatch):
    from app import affiliate_scheduler, workflow

    assert TEST_DATABASE_URL, "this test must never use DATABASE_URL"
    monkeypatch.setattr(database.settings, "database_url", TEST_DATABASE_URL)
    database.close_pool()
    monkeypatch.setattr(database, "_pool", None)
    database.run_migrations()

    suffix = uuid.uuid4().hex
    account_id = f"test-expiry-slot-{suffix}"
    timezone = "UTC"
    with database.connection() as conn:
        local_today = conn.execute(
            "SELECT (now() AT TIME ZONE 'UTC')::date AS local_today"
        ).fetchone()["local_today"]
        expired_end = local_today - timedelta(days=1)
        schedule = conn.execute(
            """
            INSERT INTO affiliate_publishing_schedules
                (account_id, timezone, starts_on, ends_on, daily_pin_limit,
                 board_name, board_description, status)
            VALUES (%s, %s, %s, %s, 1, 'Expired test board', 'Fixture only', 'active')
            RETURNING id
            """,
            (account_id, timezone, expired_end - timedelta(days=1), expired_end),
        ).fetchone()
        source = conn.execute(
            """
            INSERT INTO affiliate_product_sources
                (schedule_id, product_name, product_details, affiliate_url)
            VALUES (%s, 'Disposable product', 'Fixture only', 'https://example.invalid/item')
            RETURNING id
            """,
            (schedule["id"],),
        ).fetchone()
        job = conn.execute(
            """
            INSERT INTO affiliate_pin_jobs
                (schedule_id, source_id, run_at, local_run_date, daily_slot, idempotency_key)
            VALUES (%s, %s, now() - interval '1 hour', %s, 1, %s)
            RETURNING id
            """,
            (schedule["id"], source["id"], expired_end, f"expiry-slot-{suffix}"),
        ).fetchone()

    workflow_calls = []

    def fake_publish(*args, **kwargs):
        workflow_calls.append((args, kwargs))
        return {"published": False, "already_published": False, "product_id": None, "pin_id": None}

    monkeypatch.setattr(workflow, "publish_product_end_to_end", fake_publish)
    replacement_id = None
    try:
        result = affiliate_scheduler.run_one_due_job()
        assert result == {"claimed": False, "processed": False, "reason": "no_due_job"}
        assert workflow_calls == []

        with database.connection() as conn:
            states = conn.execute(
                """
                SELECT s.status AS schedule_status, j.status AS job_status,
                       j.attempt_count, j.locked_at
                FROM affiliate_publishing_schedules s
                JOIN affiliate_pin_jobs j ON j.schedule_id = s.id
                WHERE s.id = %s AND j.id = %s
                """,
                (schedule["id"], job["id"]),
            ).fetchone()
        assert states["schedule_status"] == "expired"
        assert states["job_status"] == "queued"
        assert states["attempt_count"] == 0
        assert states["locked_at"] is None

        with database.connection() as conn:
            replacement = conn.execute(
                """
                INSERT INTO affiliate_publishing_schedules
                    (account_id, timezone, starts_on, ends_on, daily_pin_limit,
                     board_name, board_description, status)
                VALUES (%s, 'UTC', %s, %s, 1, 'Replacement board', 'Fixture only', 'active')
                RETURNING id
                """,
                (account_id, local_today, local_today + timedelta(days=1)),
            ).fetchone()
            replacement_id = replacement["id"]
    finally:
        with database.connection() as conn:
            if replacement_id is not None:
                conn.execute(
                    "DELETE FROM affiliate_publishing_schedules WHERE id = %s",
                    (replacement_id,),
                )
            conn.execute(
                "DELETE FROM affiliate_publishing_schedules WHERE id = %s",
                (schedule["id"],),
            )
        database.close_pool()
