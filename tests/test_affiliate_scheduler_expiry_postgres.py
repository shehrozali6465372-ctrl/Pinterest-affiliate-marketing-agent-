"""PostgreSQL regression coverage for expired affiliate campaign claims."""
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
def test_worker_leaves_due_jobs_queued_when_schedule_end_date_has_passed(monkeypatch):
    from app import affiliate_scheduler, workflow

    assert TEST_DATABASE_URL, "this test must never use DATABASE_URL"
    monkeypatch.setattr(database.settings, "database_url", TEST_DATABASE_URL)
    database.close_pool()
    monkeypatch.setattr(database, "_pool", None)
    database.run_migrations()

    timezone = "Pacific/Kiritimati"
    suffix = uuid.uuid4().hex
    with database.connection() as conn:
        local_today = conn.execute(
            "SELECT (now() AT TIME ZONE %s)::date AS local_today", (timezone,)
        ).fetchone()["local_today"]
        ends_on = local_today - timedelta(days=1)
        starts_on = ends_on - timedelta(days=1)
        schedule = conn.execute(
            """
            INSERT INTO affiliate_publishing_schedules
                (account_id, timezone, starts_on, ends_on, daily_pin_limit,
                 board_name, board_description, status)
            VALUES (%s, %s, %s, %s, 1, 'Disposable test board', 'No provider calls', 'active')
            RETURNING id
            """,
            (f"test-expired-{suffix}", timezone, starts_on, ends_on),
        ).fetchone()
        source = conn.execute(
            """
            INSERT INTO affiliate_product_sources
                (schedule_id, product_name, product_details, affiliate_url)
            VALUES (%s, 'Disposable test product', 'Fixture only', 'https://example.invalid/item')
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
            (schedule["id"], source["id"], ends_on, f"expired-schedule-{suffix}"),
        ).fetchone()

    workflow_calls = []

    def fake_publish(*args, **kwargs):
        workflow_calls.append((args, kwargs))
        return {"published": False, "already_published": False, "product_id": None, "pin_id": None}

    monkeypatch.setattr(workflow, "publish_product_end_to_end", fake_publish)
    try:
        result = affiliate_scheduler.run_one_due_job()
        assert result == {"claimed": False, "processed": False, "reason": "no_due_job"}
        assert workflow_calls == []
        with database.connection() as conn:
            persisted = conn.execute(
                "SELECT status, attempt_count, locked_at FROM affiliate_pin_jobs WHERE id = %s",
                (job["id"],),
            ).fetchone()
        assert persisted["status"] == "queued"
        assert persisted["attempt_count"] == 0
        assert persisted["locked_at"] is None
    finally:
        with database.connection() as conn:
            conn.execute("DELETE FROM affiliate_publishing_schedules WHERE id = %s", (schedule["id"],))
        database.close_pool()


@pytest.mark.skipif(
    not TEST_DATABASE_URL,
    reason="TEST_DATABASE_URL is reserved for an isolated disposable PostgreSQL database",
)
def test_worker_skips_schedule_locked_by_concurrent_pause_then_claims_after_release(monkeypatch):
    from app import affiliate_scheduler, workflow

    assert TEST_DATABASE_URL, "this test must never use DATABASE_URL"
    monkeypatch.setattr(database.settings, "database_url", TEST_DATABASE_URL)
    database.close_pool()
    monkeypatch.setattr(database, "_pool", None)
    database.run_migrations()

    suffix = uuid.uuid4().hex
    with database.connection() as conn:
        local_today = conn.execute(
            "SELECT (now() AT TIME ZONE 'UTC')::date AS local_today"
        ).fetchone()["local_today"]
        schedule = conn.execute(
            """
            INSERT INTO affiliate_publishing_schedules
                (account_id, timezone, starts_on, ends_on, daily_pin_limit,
                 board_name, board_description, status)
            VALUES (%s, 'UTC', %s, %s, 1, 'Disposable test board', 'No provider calls', 'active')
            RETURNING id
            """,
            (f"test-lock-{suffix}", local_today, local_today + timedelta(days=1)),
        ).fetchone()
        source = conn.execute(
            """
            INSERT INTO affiliate_product_sources
                (schedule_id, product_name, product_details, affiliate_url)
            VALUES (%s, 'Disposable test product', 'Fixture only', 'https://example.invalid/item')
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
            (schedule["id"], source["id"], local_today, f"schedule-lock-{suffix}"),
        ).fetchone()

    workflow_calls = []

    def fake_publish(*args, **kwargs):
        workflow_calls.append((args, kwargs))
        return {"published": False, "already_published": False, "product_id": None, "pin_id": None}

    monkeypatch.setattr(workflow, "publish_product_end_to_end", fake_publish)
    try:
        with database.connection() as lock_conn:
            lock_conn.execute(
                "SELECT id FROM affiliate_publishing_schedules WHERE id = %s FOR UPDATE",
                (schedule["id"],),
            )
            blocked = affiliate_scheduler.run_one_due_job()
            assert blocked == {"claimed": False, "processed": False, "reason": "no_due_job"}
            assert workflow_calls == []
            with database.connection() as verify_conn:
                state = verify_conn.execute(
                    "SELECT status, attempt_count FROM affiliate_pin_jobs WHERE id = %s",
                    (job["id"],),
                ).fetchone()
            assert state["status"] == "queued"
            assert state["attempt_count"] == 0

        after_release = affiliate_scheduler.run_one_due_job()
        assert after_release["status"] == "succeeded"
        assert len(workflow_calls) == 1
    finally:
        with database.connection() as conn:
            conn.execute("DELETE FROM affiliate_publishing_schedules WHERE id = %s", (schedule["id"],))
        database.close_pool()
