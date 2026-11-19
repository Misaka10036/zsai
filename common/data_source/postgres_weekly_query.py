"""Read weekly MES candidates through a read-only PostgreSQL transaction."""
from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import psycopg2
from psycopg2 import sql
from psycopg2.extras import RealDictCursor

from common.data_source.postgres_weekly_snapshot import MES_WEEKLY_PROFILE, _WeeklyMesAccumulator
from common.data_source.seafile_week import WeekWindow


def _text_date_pattern(window: WeekWindow) -> str:
    # Text dates can carry offsets different from the report timezone. Include
    # adjacent calendar days, then apply the exact timestamp rule in Python.
    first = window.start.date() - timedelta(days=2)
    last = window.end.date() + timedelta(days=2)
    dates = [first + timedelta(days=index) for index in range((last - first).days + 1)]
    separated = [rf"{day.year}[-/]0?{day.month}[-/]0?{day.day}" for day in dates]
    compact = [day.strftime("%Y%m%d") for day in dates]
    return r"^(?:(?:" + "|".join(separated) + r")(?:[ Tt]|$)|(?:" + "|".join(compact) + r")(?:[ Tt]|[0-9]{6}$|$))"


def _week_predicate(columns: dict[str, str], time_fields, window: WeekWindow):
    predicates = []
    parameters = []
    for field in time_fields:
        if field not in columns:
            continue
        column = sql.Identifier(field)
        if columns[field] in {"timestamp", "timestamptz", "date"}:
            predicates.append(sql.SQL("({} >= %s AND {} < %s)").format(column, column))
            parameters.extend((window.start, window.end + timedelta(microseconds=1)))
        else:
            predicates.append(sql.SQL("btrim({}::text) ~ %s").format(column))
            parameters.append(_text_date_pattern(window))
    if not predicates:
        return None, []
    return sql.SQL(" OR ").join(predicates), parameters


def read_weekly_mes_database(config: dict, window: WeekWindow, *, schema="public", sample_limit=8, batch_size=2000, query_timeout=120, references=None) -> dict:
    """Filter by business dates on the server and stream into the shared reducer.

    The configured connector's import SQL is intentionally not executed. Only
    profile tables and columns are selected, with all identifiers quoted and
    date values bound separately from SQL.
    """
    credentials = config.get("credentials") or {}
    for key in ("host", "database"):
        if not isinstance(config.get(key), str) or not config[key].strip():
            raise ValueError(f"PostgreSQL 数据源缺少 {key}")
    for key in ("username", "password"):
        if not credentials.get(key):
            raise ValueError(f"PostgreSQL 数据源缺少 {key}")
    port = int(config.get("port") or 5432)
    if not 1 <= port <= 65535 or not 1 <= batch_size <= 10000 or not 1 <= query_timeout <= 3600:
        raise ValueError("PostgreSQL 端口、读取批量或查询超时超出允许范围")
    if not isinstance(schema, str) or not schema.strip():
        raise ValueError("PostgreSQL schema 不能为空")
    schema = schema.strip()
    connection_options = {
        "host": config["host"].strip(), "port": port, "dbname": config["database"].strip(),
        "user": credentials["username"], "password": credentials["password"], "connect_timeout": 10,
        "application_name": "ragflow_weekly_report",
    }
    if config.get("sslmode"):
        if config["sslmode"] not in {"disable", "allow", "prefer", "require", "verify-ca", "verify-full"}:
            raise ValueError("PostgreSQL SSL 模式无效")
        connection_options["sslmode"] = config["sslmode"]
    connection = None
    try:
        connection = psycopg2.connect(**connection_options)
        connection.set_session(readonly=True, isolation_level="REPEATABLE READ", autocommit=False)
        with connection.cursor(cursor_factory=RealDictCursor) as cursor:
            cursor.execute("SELECT set_config('TimeZone', %s, true), set_config('statement_timeout', %s, true)", (window.timezone, str(query_timeout * 1000)))
            cursor.execute(
                "SELECT table_name, column_name, udt_name FROM information_schema.columns WHERE table_schema = %s AND table_name = ANY(%s) ORDER BY table_name, ordinal_position",
                (schema, list(MES_WEEKLY_PROFILE)),
            )
            tables = {}
            for row in cursor.fetchall():
                tables.setdefault(row["table_name"], {})[row["column_name"]] = row["udt_name"]
        if not tables:
            raise ValueError("指定 schema 中未找到可读取的 MES 业务表，请检查库名、schema 和读取权限")
        accumulator = _WeeklyMesAccumulator(window, sample_limit, references)
        for name, spec in MES_WEEKLY_PROFILE.items():
            columns = tables.get(name)
            if not columns:
                continue
            predicate, parameters = _week_predicate(columns, spec["time"], window)
            if predicate is None:
                continue
            selected = list(dict.fromkeys(field for group in (spec["time"], spec["groups"], spec["sums"], spec["sample"]) for field in group if field in columns))
            query = sql.SQL("SELECT {} FROM {}.{} WHERE ({})").format(
                sql.SQL(", ").join(map(sql.Identifier, selected)), sql.Identifier(schema), sql.Identifier(name), predicate,
            )
            with connection.cursor(name="weekly_mes_" + uuid4().hex, cursor_factory=RealDictCursor) as cursor:
                cursor.itersize = batch_size
                cursor.execute(query, parameters)
                while rows := cursor.fetchmany(batch_size):
                    for row in rows:
                        accumulator.add_row(name, row.get)
        payload = accumulator.finish(tables, quality_scope="week_candidates")
        payload["data_quality"]["historical_time_quality_checked"] = False
        payload["source"] = {
            "type": "postgresql", "database": config["database"].strip(), "schema": schema,
            "read_at": datetime.now(UTC).isoformat(), "consistency": "repeatable_read", "read_only": True,
        }
        return payload
    except psycopg2.Error as exc:
        # Database error text can include connection details or server-provided
        # values. The canvas and LLM receive only an error code and a fixed hint.
        code = exc.pgcode or type(exc).__name__
        if not re.fullmatch(r"[A-Za-z0-9_]+", code):
            code = "database_error"
        raise ValueError(f"PostgreSQL 读取失败（{code}），请检查连接、读取权限和查询超时设置") from None
    finally:
        if connection is not None:
            connection.close()
