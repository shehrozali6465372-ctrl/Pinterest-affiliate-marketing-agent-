"""Migration 019 backfills only valid provider Pin timestamps from existing metadata."""
from __future__ import annotations

import os
from pathlib import Path
import uuid

import psycopg
from psycopg.rows import dict_row
import pytest


TEST_DATABASE_URL = os.getenv("TEST_DATABASE_URL")


@pytest.mark.skipif(
    not TEST_DATABASE_URL,
    reason="TEST_DATABASE_URL is reserved for an isolated disposable PostgreSQL database",
)
def test_daily_observation_migration_backfills_valid_provider_created_at():
    assert TEST_DATABASE_URL, "this test must never use DATABASE_URL"
    schema = f"test_migration_019_{uuid.uuid4().hex}"

    with psycopg.connect(TEST_DATABASE_URL, row_factory=dict_row) as conn:
        conn.execute(f'CREATE SCHEMA "{schema}"')
        try:
            conn.execute(f'SET search_path TO "{schema}"')
            conn.execute(
                """
                CREATE TABLE pin_publications (
                    id BIGSERIAL PRIMARY KEY,
                    response_metadata JSONB,
                    pinterest_created_at TIMESTAMPTZ
                )
                """
            )
            conn.execute("CREATE TABLE learning_loop_runs (id BIGSERIAL PRIMARY KEY)")
            conn.execute("CREATE TABLE learning_loop_pin_results (id BIGSERIAL PRIMARY KEY)")
            rows = conn.execute(
                """
                INSERT INTO pin_publications (response_metadata, pinterest_created_at)
                VALUES
                    ('{"created_at":"2026-12-08T14:30:00Z"}', NULL),
                    ('{"created_at":"not-a-timestamp"}', NULL),
                    ('{}', NULL),
                    ('{"created_at":"2026-12-08T14:30:00Z"}', '2026-12-07T00:00:00Z')
                RETURNING id
                """
            ).fetchall()

            migration = (
                Path(__file__).resolve().parents[1]
                / "migrations"
                / "019_create_daily_analytics_observations.sql"
            )
            conn.execute(migration.read_text(encoding="utf-8"))

            actual = conn.execute(
                """
                SELECT id, pinterest_created_at
                FROM pin_publications
                ORDER BY id
                """
            ).fetchall()
            assert actual[0]["pinterest_created_at"].isoformat() == "2026-12-08T14:30:00+00:00"
            assert actual[1]["pinterest_created_at"] is None
            assert actual[2]["pinterest_created_at"] is None
            assert actual[3]["pinterest_created_at"].isoformat() == "2026-12-07T00:00:00+00:00"
            assert len(rows) == 4
        finally:
            conn.execute("SET search_path TO public")
            conn.execute(f'DROP SCHEMA "{schema}" CASCADE')
