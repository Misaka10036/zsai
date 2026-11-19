#
#  Copyright 2026 The InfiniFlow Authors. All Rights Reserved.
#
from io import BufferedReader, BytesIO
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from agent.tools.production_data import ProductionData, ProductionDataParam, SnapshotNotFound, _SnapshotStream
from common.data_source.postgres_weekly_snapshot import format_weekly_mes_data


def _tool(skip_if_missing):
    tool = ProductionData.__new__(ProductionData)
    param = ProductionDataParam()
    param.skip_if_missing = skip_if_missing
    param.timezone = "Asia/Shanghai"
    param.week_mode = "this_week"
    tool._param = param
    tool.check_if_canceled = lambda *args, **kwargs: False
    outputs = {}

    def set_output(key, value):
        outputs[key] = value

    tool.set_output = set_output
    tool._canvas = SimpleNamespace(get_variable_value=lambda _name: "")
    tool._connector_row = lambda: object()
    tool._client_and_scope = lambda _connector: (object(), {})
    return tool, outputs


def test_missing_snapshot_is_skipped_without_failing_the_run():
    tool, outputs = _tool(True)

    def missing(_client, _scope):
        raise SnapshotNotFound("配置的 Seafile 目录中没有匹配的 .sql 或 .sql.gz PostgreSQL 镜像。")

    tool._latest_snapshot = missing
    tool._invoke()
    assert "_ERROR" not in outputs
    assert outputs["json"]["coverage_status"] == "skipped"
    assert outputs["json"]["week_id"]
    assert "已跳过生产数据" in outputs["formalized_content"]
    assert "读取失败" not in outputs["formalized_content"]


def test_missing_snapshot_still_fails_when_skip_is_off():
    tool, outputs = _tool(False)
    tool._latest_snapshot = lambda _client, _scope: (_ for _ in ()).throw(SnapshotNotFound("missing"))
    tool._invoke()
    assert outputs["_ERROR"] == "missing"
    assert outputs["json"]["coverage_status"] == "error"


def test_other_failures_still_stop_the_run_when_skip_is_on():
    tool, outputs = _tool(True)

    def broken():
        raise ValueError("Seafile connector is not accessible")

    tool._connector_row = broken
    tool._invoke()
    assert "not accessible" in outputs["_ERROR"]
    assert outputs["json"]["coverage_status"] == "error"


def test_skipped_summary_does_not_claim_empty_tables():
    text = format_weekly_mes_data({"coverage_status": "skipped", "week_id": "2026-W38", "start": "a", "end": "b", "weekly_rows": 0})
    assert "已跳过生产数据" in text
    assert "生产事实表" not in text


def test_postgres_mode_uses_database_reader_without_opening_seafile():
    tool, outputs = _tool(True)
    tool._param.source_type = "postgresql"
    tool._connector_row = lambda: SimpleNamespace(config={"host": "test-db"})
    tool._client_and_scope = lambda _: pytest.fail("direct mode must not browse snapshots")
    payload = {"week_id": "2026-W28", "start": "2026-07-06", "end": "2026-07-12", "tables": [], "weekly_rows": 0, "coverage_status": "empty", "source": {"type": "postgresql", "read_at": "2026-07-08"}}
    with patch("agent.tools.production_data.read_weekly_mes_database", return_value=payload) as read:
        tool._invoke()
    assert read.call_args.kwargs["schema"] == "public"
    assert outputs["json"] == payload
    assert "PostgreSQL 按周只读查询" in outputs["formalized_content"]
    assert "历史快照" not in outputs["formalized_content"]


def test_postgres_connection_failure_is_not_skipped():
    tool, outputs = _tool(True)
    tool._param.source_type = "postgresql"
    tool._connector_row = lambda: SimpleNamespace(config={})
    with patch("agent.tools.production_data.read_weekly_mes_database", side_effect=ValueError("连接失败")):
        tool._invoke()
    assert outputs["_ERROR"] == "连接失败"
    assert outputs["json"]["coverage_status"] == "error"


def test_postgres_parameter_validation_ignores_inactive_filename_rule():
    param = ProductionDataParam()
    param.source_type = "postgresql"
    param.filename_regex = "["
    param.check()
    param.postgres_batch_size = 10001
    with pytest.raises(ValueError):
        param.check()


def test_postgres_connector_from_another_tenant_is_rejected_before_reading_config():
    tool, _outputs = _tool(False)
    tool._param.source_type = "postgresql"
    tool._param.connector_id = "foreign-connector"
    tool._canvas.get_tenant_id = lambda: "canvas-owner"
    with patch("api.db.services.connector_service.ConnectorService.accessible", return_value=False) as accessible, patch("api.db.services.connector_service.ConnectorService.get_by_id") as get, pytest.raises(PermissionError):
        ProductionData._connector_row(tool)
    accessible.assert_called_once_with("foreign-connector", "canvas-owner")
    get.assert_not_called()


def test_postgres_mode_rejects_a_seafile_connector():
    tool, _outputs = _tool(False)
    tool._param.source_type = "postgresql"
    tool._param.connector_id = "connector"
    tool._canvas.get_tenant_id = lambda: "canvas-owner"
    with patch("api.db.services.connector_service.ConnectorService.accessible", return_value=True), patch("api.db.services.connector_service.ConnectorService.get_by_id", return_value=(True, SimpleNamespace(source="seafile"))), pytest.raises(ValueError, match="requires a postgresql connector"):
        ProductionData._connector_row(tool)


class _RangeClient:
    def __init__(self, content, *, status=206, truncate=False):
        self.content = content
        self.status = status
        self.truncate = truncate
        self.ranges = []
        self.responses = []

    def open_download(self, _url, timeout, *, byte_range):
        start, end = byte_range
        self.ranges.append(byte_range)
        raw = BytesIO(self.content[start:end + 1][:-1] if self.truncate else self.content[start:end + 1])
        response = SimpleNamespace(status_code=self.status, headers={"Content-Range": f"bytes {start}-{end}/{len(self.content)}"}, raw=raw, close=raw.close)
        self.responses.append(response)
        return response


def test_snapshot_stream_reassembles_ranges_and_closes_each_response():
    content = b"snapshot bytes\n" * 1_200_000
    client = _RangeClient(content)
    with BufferedReader(_SnapshotStream(client, "https://seafile.test/file", len(content), 60)) as stream:
        assert stream.read() == content
    boundary = 16 * 1024 * 1024
    assert client.ranges == [(0, boundary - 1), (boundary, len(content) - 1)]
    assert all(response.raw.closed for response in client.responses)


@pytest.mark.parametrize("status,truncate", [(200, False), (206, True)])
def test_snapshot_stream_rejects_ignored_ranges_and_truncated_responses(status, truncate):
    client = _RangeClient(b"snapshot", status=status, truncate=truncate)
    with BufferedReader(_SnapshotStream(client, "https://seafile.test/file", 8, 60)) as stream, pytest.raises((ValueError, OSError)):
        stream.read()
    assert all(response.raw.closed for response in client.responses)


def test_snapshot_stream_resumes_at_last_delivered_byte_after_timeout():
    content = b"a snapshot that must not repeat or lose bytes"
    client = _RangeClient(content)
    original_open = client.open_download
    failed = False

    class InterruptedRead(BytesIO):
        def read(self, size=-1):
            nonlocal failed
            if self.tell() >= 8 and not failed:
                failed = True
                raise TimeoutError("temporary network failure")
            return super().read(min(size, 8))

    def flaky_open(url, timeout, *, byte_range):
        response = original_open(url, timeout, byte_range=byte_range)
        if len(client.ranges) == 1:
            response.raw.close()
            response.raw = InterruptedRead(content)
            response.close = response.raw.close
        return response

    client.open_download = flaky_open
    with BufferedReader(_SnapshotStream(client, "https://seafile.test/file", len(content), 60)) as stream:
        assert stream.read() == content
    assert client.ranges == [(0, len(content) - 1), (8, len(content) - 1)]
    assert all(response.raw.closed for response in client.responses)
