"""The pgvector store connects with psycopg (libpq), which rejects asyncpg's ?ssl= option."""

import pytest

psycopg = pytest.importorskip("psycopg")
from psycopg.conninfo import conninfo_to_dict  # noqa: E402

from app.database.pgvector_store import _libpq_dsn  # noqa: E402


@pytest.mark.parametrize("raw, mode", [
    ("postgresql://u:p@ep-x.us-east-2.aws.neon.tech/db?ssl=require", "require"),
    ("postgresql://u:p@ep-x.us-east-2.aws.neon.tech/db?ssl=true", "require"),
    ("postgresql://u:p@localhost/db?ssl=disable", "disable"),
])
def test_asyncpg_ssl_option_becomes_sslmode(raw, mode):
    dsn = _libpq_dsn(raw)
    params = conninfo_to_dict(dsn)  # raises on an option libpq does not know
    assert params["sslmode"] == mode
    assert "ssl" not in params


def test_existing_sslmode_wins_and_neon_extras_are_dropped():
    dsn = _libpq_dsn("postgresql://u:p@ep-x-pooler.us-east-2.aws.neon.tech/db?sslmode=verify-full&ssl=require&channel_binding=require")
    params = conninfo_to_dict(dsn)
    assert params["sslmode"] == "verify-full"
    assert "channel_binding" not in params
    assert "-pooler" not in params["host"]


def test_plain_url_is_left_alone():
    assert conninfo_to_dict(_libpq_dsn("postgresql://u:p@localhost:5432/db"))["dbname"] == "db"
