"""Shared fixtures. Set TEST_DATABASE_URL to a throwaway Postgres to run every test."""

import os

import pytest
from sqlalchemy import text

from governance import Store, create_schema, make_engine

TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL")
needs_postgres = pytest.mark.skipif(not TEST_DATABASE_URL, reason="TEST_DATABASE_URL is not set")


@pytest.fixture
def pg():
    """An empty Postgres schema. Everything in the test database is dropped first."""
    engine = make_engine(TEST_DATABASE_URL)
    with engine.begin() as conn:
        conn.execute(text("DROP SCHEMA public CASCADE"))
        conn.execute(text("CREATE SCHEMA public"))
    create_schema(engine)
    yield engine
    engine.dispose()


@pytest.fixture(params=["sqlite", pytest.param("postgres", marks=needs_postgres)])
def store(request, tmp_path):
    target = request.getfixturevalue("pg") if request.param == "postgres" else str(tmp_path / "g.db")
    s = Store(target, actor="ann")
    yield s
    s.close()
