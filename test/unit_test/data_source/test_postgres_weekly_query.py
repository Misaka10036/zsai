import re
from datetime import datetime
from decimal import Decimal
from unittest.mock import patch
from zoneinfo import ZoneInfo

import psycopg2
import pytest

from common.data_source.postgres_weekly_query import _text_date_pattern, read_weekly_mes_database
from common.data_source.seafile_week import resolve_week


def _window():
    return resolve_week(now=datetime(2026, 7, 14, tzinfo=ZoneInfo("Asia/Shanghai")), query="2026-W28")


CONFIG = {"host": "db.test", "database": "mes", "credentials": {"username": "reader", "password": "test-secret"}}


class _Cursor:
    def __init__(self, connection, name):
        self.connection = connection
        self.name = name
        self.itersize = None
        self.rows = iter([
            {"start_time": datetime(2026, 7, 8, 9), "num": Decimal("2.5"), "stat_code": "A"},
            {"start_time": datetime(2026, 7, 13), "num": Decimal(100), "stat_code": "B"},
        ])

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def execute(self, query, parameters):
        self.connection.queries.append((self.name, query, parameters))

    def fetchall(self):
        assert self.name is None, "data rows must not use fetchall"
        return [{"table_name": "prod_req", "column_name": name, "udt_name": kind} for name, kind in (("start_time", "timestamp"), ("num", "numeric"), ("stat_code", "text"))]

    def fetchmany(self, size):
        self.connection.batch_sizes.append(size)
        try:
            return [next(self.rows)]
        except StopIteration:
            return []


class _Connection:
    def __init__(self):
        self.queries = []
        self.batch_sizes = []
        self.closed = False
        self.session = None

    def set_session(self, **kwargs):
        self.session = kwargs

    def cursor(self, *, name=None, **_kwargs):
        return _Cursor(self, name)

    def close(self):
        self.closed = True


def test_direct_read_is_read_only_batched_and_uses_shared_date_rules():
    connection = _Connection()
    with patch("common.data_source.postgres_weekly_query.psycopg2.connect", return_value=connection):
        result = read_weekly_mes_database(CONFIG, _window(), batch_size=1)
    assert connection.session == {"readonly": True, "isolation_level": "REPEATABLE READ", "autocommit": False}
    assert connection.closed
    assert connection.batch_sizes == [1, 1, 1]
    assert result["weekly_rows"] == 1, result
    assert result["tables"][0]["sums"]["num"] == "2.5"
    assert result["source"]["type"] == "postgresql"
    assert result["data_quality"]["scope"] == "week_candidates"
    assert result["data_quality"]["historical_time_quality_checked"] is False
    data_queries = [(name, params) for name, _query, params in connection.queries if name]
    assert len(data_queries) == 1
    assert data_queries[0][1][0] == _window().start
    assert data_queries[0][1][1].date().isoformat() == "2026-07-13"


@pytest.mark.parametrize("value", ["2026-07-06T01:02:03+08:00", "2026/7/6 01:02:03", "20260706010203", "2026-07-05T20:00:00Z"])
def test_text_candidates_include_supported_formats_and_timezone_boundary(value):
    assert re.search(_text_date_pattern(_window()), value)


def test_text_candidates_do_not_match_unrelated_history():
    assert not re.search(_text_date_pattern(_window()), "2025-07-06T01:02:03")


def test_database_errors_do_not_expose_credentials():
    with patch("common.data_source.postgres_weekly_query.psycopg2.connect", side_effect=psycopg2.OperationalError("password=test-secret")), pytest.raises(ValueError) as error:
        read_weekly_mes_database(CONFIG, _window())
    assert "test-secret" not in str(error.value)
    assert "OperationalError" in str(error.value)


@pytest.mark.parametrize("kwargs", [{"batch_size": 0}, {"query_timeout": 3601}, {"schema": ""}])
def test_invalid_read_settings_fail_before_connecting(kwargs):
    with patch("common.data_source.postgres_weekly_query.psycopg2.connect") as connect, pytest.raises(ValueError):
        read_weekly_mes_database(CONFIG, _window(), **kwargs)
    connect.assert_not_called()
