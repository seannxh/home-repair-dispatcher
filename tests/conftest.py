"""Tests that need PostgreSQL run only when TEST_DATABASE_URL points at a throwaway database. The README shows how."""
import os

import pytest

URL = os.environ.get("TEST_DATABASE_URL", "")


@pytest.fixture
def postgres_url():
    if not URL:
        pytest.skip("TEST_DATABASE_URL isn't set")
    import psycopg

    with psycopg.connect(URL, autocommit=True) as db:
        assert db.info.dbname.endswith("_test"), "these tests wipe the database, so its name must end in _test"
        db.execute("DROP SCHEMA public CASCADE")
        db.execute("CREATE SCHEMA public")
    return URL


@pytest.fixture
def postgres(postgres_url):
    from app.db import Postgres

    base = Postgres(postgres_url)
    yield base
    base.close()
