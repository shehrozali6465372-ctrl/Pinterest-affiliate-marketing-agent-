"""PostgreSQL integration coverage for fair Learning Loop Pin selection across runs."""
from __future__ import annotations

import os
import uuid
from datetime import date, timedelta

import pytest

from app import database


TEST_DATABASE_URL = os.getenv("TEST_DATABASE_URL")


@pytest.mark.skipif(
    not TEST_DATABASE_URL,
    reason="TEST_DATABASE_URL is reserved for an isolated disposable PostgreSQL database",
)
def test_deferred_pins_do_not_reset_fair_selection_order(monkeypatch):
    from app.learning import _select_published_pins

    assert TEST_DATABASE_URL, "this test must never use DATABASE_URL"
    monkeypatch.setattr(database.settings, "database_url", TEST_DATABASE_URL)
    database.close_pool()
    monkeypatch.setattr(database, "_pool", None)
    database.run_migrations()

    suffix = uuid.uuid4().hex
    account_id = f"pinterest:learning-fairness-{suffix}"
    product = database.create_product(
        product_name=f"Learning fairness {suffix}",
        product_details="Disposable PostgreSQL fixture only",
        image_url=None,
        affiliate_url="https://example.invalid/fairness",
        idempotency_key=f"learning-fairness-{suffix}",
    )
    content = database.create_content_version(
        product_id=product["id"],
        provider="test-stub",
        model_id="integration-test",
        prompt_version="fairness-test",
        pin_idea="fixture only",
        title="fixture only",
        description="fixture only",
        alt_text="fixture only",
    )

    publication_ids = {}
    run_ids = []
    try:
        for name in ("never", "deferred", "checked-old", "checked-recent"):
            reservation = database.begin_publish_attempt(
                product_id=product["id"],
                content_version_id=content["id"],
                board_id=f"board-{name}-{suffix}",
                account_id=account_id,
            )
            saved = database.finish_publish_attempt(
                reservation["id"],
                status="succeeded",
                pinterest_pin_id=f"pin-{name}-{suffix}",
                response_metadata={"fixture": True},
            )
            publication_ids[name] = saved["id"]

        with database.connection() as conn:
            # The fallback ordering is deterministic; the test isolates the
            # last actual provider-attempt timestamp from ordinary row recency.
            conn.execute(
                "UPDATE pin_publications SET updated_at = now() - interval '1 day' WHERE id = %s",
                (publication_ids["never"],),
            )
            conn.execute(
                "UPDATE pin_publications SET updated_at = now() - interval '2 days' WHERE id = %s",
                (publication_ids["deferred"],),
            )
            conn.execute(
                "UPDATE pin_publications SET updated_at = now() - interval '3 days' WHERE id = %s",
                (publication_ids["checked-old"],),
            )
            conn.execute(
                "UPDATE pin_publications SET updated_at = now() - interval '4 days' WHERE id = %s",
                (publication_ids["checked-recent"],),
            )

            statuses = {
                "deferred": ("deferred", "run_budget", False, "1 hour"),
                "checked-old": ("succeeded", None, True, "10 days"),
                "checked-recent": ("failed", "pinterest_http_error", False, "1 hour"),
            }
            for name, (status, failure_stage, snapshot_saved, age) in statuses.items():
                run = conn.execute(
                    """
                    INSERT INTO learning_loop_runs (account_id, period_start, period_end, status)
                    VALUES (%s, %s, %s, 'partial') RETURNING id
                    """,
                    (account_id, date.today() - timedelta(days=30), date.today()),
                ).fetchone()
                run_ids.append(run["id"])
                conn.execute(
                    """
                    INSERT INTO learning_loop_pin_results
                        (run_id, publication_id, pinterest_pin_id, status,
                         failure_stage, snapshot_saved, created_at)
                    VALUES (%s, %s, %s, %s, %s, %s, now() - %s::interval)
                    """,
                    (
                        run["id"], publication_ids[name], f"pin-{name}-{suffix}",
                        status, failure_stage, snapshot_saved, age,
                    ),
                )

        selected = _select_published_pins(account_id)
        selected_names = {
            row["pinterest_pin_id"]: name for name, _ in publication_ids.items()
            for row in selected if row["publication_id"] == publication_ids[name]
        }
        ordered_names = [
            next(name for name, publication_id in publication_ids.items()
                 if publication_id == row["publication_id"])
            for row in selected
        ]
        assert ordered_names == ["never", "deferred", "checked-old", "checked-recent"]
        assert selected_names
    finally:
        with database.connection() as conn:
            if run_ids:
                conn.execute("DELETE FROM learning_loop_runs WHERE id = ANY(%s)", (run_ids,))
            conn.execute("DELETE FROM products WHERE id = %s", (product["id"],))
        database.close_pool()
