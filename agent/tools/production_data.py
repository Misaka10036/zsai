#
#  Copyright 2026 The InfiniFlow Authors. All Rights Reserved.
#
#  Licensed under the Apache License, Version 2.0 (the "License");
#
from __future__ import annotations

import gzip
import io
import logging
import os
import re
from abc import ABC
from datetime import UTC, datetime
from typing import Any

from requests.exceptions import RequestException
from urllib3.exceptions import HTTPError

from agent.tools.base import ToolMeta, ToolParamBase
from agent.tools.seafile import Seafile
from common.connection_utils import timeout
from common.data_source.postgres_weekly_query import read_weekly_mes_database
from common.data_source.postgres_weekly_snapshot import extract_weekly_mes_data, format_weekly_mes_data, references_in_daily_entries
from common.data_source.seafile_week import completed_daily_window, normalise_path, parse_mtime, resolve_week
from common.data_source.weekly_report import weekly_report_evidence

logger = logging.getLogger(__name__)
DEFAULT_SNAPSHOT_REGEX = r".*\.sql(?:\.gz)?$"


class _SnapshotStream(io.RawIOBase):
    """Read bounded HTTP ranges in order without buffering the snapshot."""

    def __init__(self, client, url, size, timeout):
        self._client = client
        self._url = url
        self._size = size
        self._timeout = timeout
        self._position = 0
        self._response = None
        self._remaining = 0

    def readable(self):
        return True

    def readinto(self, buffer):
        if self.closed:
            raise ValueError("Snapshot stream is closed")
        if not buffer:
            return 0
        if self._position >= self._size:
            return 0
        for attempt in range(3):
            try:
                if self._response is None:
                    end = min(self._position + 16 * 1024 * 1024, self._size) - 1
                    response = self._client.open_download(self._url, timeout=self._timeout, byte_range=(self._position, end))
                    expected = f"bytes {self._position}-{end}/{self._size}"
                    if response.status_code != 206 or response.headers.get("Content-Range") != expected:
                        response.close()
                        raise ValueError("Snapshot server did not return the requested byte range")
                    self._response = response
                    self._remaining = end - self._position + 1
                chunk = self._response.raw.read(min(len(buffer), self._remaining))
                if not chunk:
                    raise OSError("Snapshot download ended before the requested range was complete")
                break
            except (HTTPError, RequestException, OSError):
                if self._response is not None:
                    self._response.close()
                    self._response = None
                if attempt == 2:
                    raise
                logger.warning("Resuming snapshot download at byte %d after a transfer failure", self._position)
        buffer[:len(chunk)] = chunk
        self._position += len(chunk)
        self._remaining -= len(chunk)
        if self._remaining == 0:
            self._response.close()
            self._response = None
        return len(chunk)

    def close(self):
        if self._response is not None:
            self._response.close()
            self._response = None
        super().close()


class SnapshotNotFound(ValueError):
    """No snapshot file matched the configured library, directory, and filename pattern."""


class ProductionDataParam(ToolParamBase):
    def __init__(self):
        self.meta: ToolMeta = {
            "name": "fetch_weekly_production_data",
            "description": "Read weekly production facts from a Seafile PostgreSQL dump or a read-only PostgreSQL connection.",
            "parameters": {},
        }
        super().__init__()
        self.connector_id = ""
        self.source_type = "snapshot"
        self.postgres_schema = "public"
        self.postgres_batch_size = 2000
        self.query_timeout = 120
        self.path = "/"
        self.default_repo_id = ""
        self.filename_regex = DEFAULT_SNAPSHOT_REGEX
        self.week_mode = "this_week"
        self.timezone = "Asia/Shanghai"
        self.download_hosts: list[str] = []
        self.sample_limit = 8
        self.skip_if_missing = False
        self.daily_data = ""

    def check(self):
        if self.source_type not in {"snapshot", "postgresql"}:
            raise ValueError("ProductionData source_type must be snapshot or postgresql")
        self.check_positive_integer(self.sample_limit, "Sample limit")
        self.check_boolean(self.skip_if_missing, "Skip when no snapshot file")
        if self.source_type == "postgresql":
            if not isinstance(self.postgres_schema, str) or not self.postgres_schema.strip():
                raise ValueError("PostgreSQL schema cannot be empty")
            self.check_positive_integer(self.postgres_batch_size, "PostgreSQL batch size")
            self.check_positive_integer(self.query_timeout, "PostgreSQL query timeout")
            if self.postgres_batch_size > 10000 or self.query_timeout > 3600:
                raise ValueError("PostgreSQL batch size or query timeout exceeds the limit")
        else:
            try:
                re.compile(self.filename_regex or DEFAULT_SNAPSHOT_REGEX)
            except re.error as exc:
                raise ValueError(f"invalid snapshot filename_regex: {exc}") from exc

    def get_input_form(self) -> dict[str, dict]:
        return {}


class ProductionData(Seafile, ABC):
    """Read weekly MES facts from the selected source into a common report shape."""

    component_name = "ProductionData"

    def _connector_row(self):
        from api.db.services.connector_service import ConnectorService

        connector_id = (self._param.connector_id or "").strip()
        if not connector_id:
            raise ValueError("ProductionData connector_id is required on the node")
        if not ConnectorService.accessible(connector_id, self._canvas.get_tenant_id()):
            raise PermissionError("ProductionData connector is not accessible to this canvas owner")
        ok, connector = ConnectorService.get_by_id(connector_id)
        if not ok:
            raise ValueError("ProductionData connector was not found")
        expected = "postgresql" if self._param.source_type == "postgresql" else "seafile"
        if (getattr(connector, "source", "") or "").lower() != expected:
            raise ValueError(f"ProductionData requires a {expected} connector for the selected source type")
        return connector

    def _walk_snapshots(self, client, repo_id: str, root: str) -> list[dict[str, Any]]:
        pattern = re.compile(self._param.filename_regex or DEFAULT_SNAPSHOT_REGEX, re.IGNORECASE)
        found: list[dict[str, Any]] = []

        def walk(path: str) -> None:
            for entry in client.list_dir(repo_id, path):
                name = str(entry.get("name") or "")
                item_path = f"{path.rstrip('/')}/{name}"
                if entry.get("type") == "dir":
                    walk(item_path)
                elif entry.get("type") == "file" and pattern.fullmatch(name):
                    found.append(
                        {
                            "repo_id": repo_id,
                            "path": normalise_path(item_path),
                            "name": name,
                            "size": int(entry.get("size") or 0),
                            "mtime": parse_mtime(entry.get("mtime")),
                        }
                    )

        walk(root)
        return found

    def _latest_snapshot(self, client, scope: dict[str, Any]) -> dict[str, Any]:
        targets = self._resolve_search_targets(client, scope, {})
        if self._param.daily_data and len(targets) != 1:
            raise ValueError("请为生产数据库镜像指定唯一的 Seafile 资料库和目录。")
        files: list[dict[str, Any]] = []
        for repo_id, root in targets:
            files.extend(self._walk_snapshots(client, repo_id, root))
        if not files:
            raise SnapshotNotFound("配置的 Seafile 目录中没有匹配的 .sql 或 .sql.gz PostgreSQL 镜像。")
        return max(files, key=lambda item: (item["mtime"], item["name"]))

    def _read_snapshot(self, client, item: dict[str, Any], window, *, references=None) -> dict:
        link = client.get_download_link(item["repo_id"], item["path"])
        if not link:
            raise ValueError(f"Seafile 没有返回镜像下载地址：{item['path']}")
        source = _SnapshotStream(client, link, item["size"], int(os.environ.get("PRODUCTION_SNAPSHOT_READ_TIMEOUT", "60")))
        try:
            binary = io.BufferedReader(source)
            if item["name"].lower().endswith(".gz"):
                binary = gzip.GzipFile(fileobj=binary)
            text = io.TextIOWrapper(binary, encoding="utf-8", errors="replace", newline="")
            try:
                return extract_weekly_mes_data(text, window, sample_limit=int(self._param.sample_limit), references=references)
            finally:
                text.detach()
        finally:
            source.close()

    @timeout(int(os.environ.get("PRODUCTION_SNAPSHOT_EXEC_TIMEOUT", "1800")))
    def _invoke(self, **kwargs):
        if self.check_if_canceled("ProductionData processing"):
            return
        try:
            connector = self._connector_row()
            references = None
            if self._param.daily_data:
                daily = self._canvas.get_variable_value(self._param.daily_data)
                window = completed_daily_window(daily)
                references = references_in_daily_entries(daily["daily_entries"])
            else:
                window = resolve_week(
                    now=datetime.now(UTC),
                    timezone_name=self._param.timezone or "Asia/Shanghai",
                    week_mode=self._param.week_mode or "this_week",
                    query=self._canvas.get_variable_value("sys.query") or "",
                )
            if self._param.source_type == "postgresql":
                payload = read_weekly_mes_database(
                    connector.config or {}, window, schema=self._param.postgres_schema.strip(),
                    sample_limit=int(self._param.sample_limit), batch_size=int(self._param.postgres_batch_size),
                    query_timeout=int(self._param.query_timeout), references=references,
                )
            else:
                client, scope = self._client_and_scope(connector)
                try:
                    snapshot = self._latest_snapshot(client, scope)
                except SnapshotNotFound as exc:
                    if not self._param.skip_if_missing:
                        raise
                    logger.info("ProductionData skipped because no snapshot file was found: %s", exc)
                    payload = {
                        "coverage_status": "skipped", "weekly_rows": 0, "tables": [], "week_id": window.week_id,
                        "start": window.start.isoformat(), "end": window.end.isoformat(), "skipped": True,
                    }
                else:
                    payload = self._read_snapshot(client, snapshot, window, references=references)
                    payload["snapshot"] = {
                        "repo_id": snapshot["repo_id"], "path": snapshot["path"], "name": snapshot["name"],
                        "size": snapshot["size"], "mtime": snapshot["mtime"].isoformat(),
                    }
            if self._param.daily_data and payload["coverage_status"] != "complete":
                quality = payload.get("data_quality") or {}
                missing = quality.get("missing_tables", []) + quality.get("missing_time_columns", [])
                detail = f"未取得所需业务表或日期列：{'、'.join(missing)}。" if missing else ""
                self.set_output("_ERROR", f"生产数据未通过覆盖检查（{payload['coverage_status']}）。{detail}")
            elif self._param.daily_data:
                query = self._canvas.get_variable_value("sys.query") or ""
                simulated = bool(re.search(r"模拟日报.*模拟\s*MES", query, re.IGNORECASE))
                evidence, notes = weekly_report_evidence(daily, payload, simulated=simulated)
                self.set_output("report_evidence", evidence)
                self.set_output("report_sources", notes)
        except Exception as exc:
            logger.exception("ProductionData failed")
            payload = {"coverage_status": "error", "weekly_rows": 0, "tables": [], "week_id": "", "error": str(exc)}
            self.set_output("_ERROR", str(exc))
        formalized = format_weekly_mes_data(payload)
        self.set_output("json", payload)
        self.set_output("formalized_content", formalized)
        self.set_output("week_id", payload.get("week_id") or "")
        return payload
