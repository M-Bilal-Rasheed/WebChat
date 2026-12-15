"""Date filter on conversations: the dashboard sends zoned times, the database stores naive UTC.

Passing a zoned datetime to the database failed with "can't subtract offset-naive and
offset-aware datetimes", so filtering conversations by date returned an error.
"""
from datetime import datetime

import pytest
from fastapi import HTTPException

from app.routes.conversations import parse_utc_datetime


def test_utc_z_time_becomes_naive_utc():
    assert parse_utc_datetime("2026-11-12T19:00:00.000Z", "date_from") == datetime(2026, 11, 12, 19, 0)


def test_local_offset_is_converted_to_utc():
    # Midnight of 13 Nov in Pakistan (+05:00) is 19:00 on 12 Nov in UTC
    assert parse_utc_datetime("2026-11-13T00:00:00+05:00", "date_from") == datetime(2026, 11, 12, 19, 0)


def test_naive_time_is_kept_and_empty_is_none():
    assert parse_utc_datetime("2026-11-13T10:30:00", "date_to") == datetime(2026, 11, 13, 10, 30)
    assert parse_utc_datetime(None, "date_to") is None
    assert parse_utc_datetime("", "date_to") is None


def test_bad_date_is_a_400():
    with pytest.raises(HTTPException) as err:
        parse_utc_datetime("13/11/2026", "date_from")
    assert err.value.status_code == 400
