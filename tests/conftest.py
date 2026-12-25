import os
import sys
import uuid
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


@pytest.fixture(scope="session")
def dsn():
    """A fresh, migrated database per test session. Set TEST_DATABASE_URL to any local Postgres 15+ superuser URL."""
    base = os.environ.get("TEST_DATABASE_URL")
    if not base:
        pytest.skip("TEST_DATABASE_URL is not set")
    import psycopg
    from psycopg.conninfo import make_conninfo

    from src.database.migrate import migrate
    name = f"factory_test_{uuid.uuid4().hex[:8]}"
    with psycopg.connect(base, autocommit=True) as c:
        c.execute(f'create database "{name}"')
    url = make_conninfo(base, dbname=name)
    migrate(url)
    yield url
    with psycopg.connect(base, autocommit=True) as c:
        c.execute(f'drop database "{name}" with (force)')
