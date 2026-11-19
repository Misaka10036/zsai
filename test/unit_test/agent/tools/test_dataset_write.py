#
#  Copyright 2026 The InfiniFlow Authors. All Rights Reserved.
#
#  Licensed under the Apache License, Version 2.0 (the "License");
#  you may not use this file except in compliance with the License.
#  You may obtain a copy of the License at
#
#      http://www.apache.org/licenses/LICENSE-2.0
#
#  Unless required by applicable law or agreed to in writing, software
#  distributed under the License is distributed on an "AS IS" BASIS,
#  WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
#  See the License for the specific language governing permissions and
#  limitations under the License.
#
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import MagicMock
from zipfile import ZipFile

import pytest

from agent.tools.dataset_write import DatasetWrite, DatasetWriteParam
from common.data_source.seafile_week import weekly_report_filename
from common.data_source.weekly_report import render_weekly_report


def _make_tool(output_format="md", repo="周报", path="/", connector_id="conn-1"):
    tool = DatasetWrite.__new__(DatasetWrite)
    param = DatasetWriteParam()
    param.output_format = output_format
    param.seafile_repo_id = repo
    param.seafile_path = path
    param.seafile_connector_id = connector_id
    param.dataset_ids = ["kb-1"]
    param.publish_policy = "auto"
    param.language = "zh"
    tool._param = param
    tool.check_if_canceled = lambda *a, **k: False
    outputs = {}
    tool.set_output = lambda k, v: outputs.__setitem__(k, v)
    tool.output = lambda k=None: outputs.get(k) if k else outputs
    tool._canvas = SimpleNamespace(
        get_tenant_id=lambda: "tenant-1",
        get_variable_value=lambda value: value,
    )
    return tool, outputs


def _word_document(blob):
    with ZipFile(BytesIO(blob)) as archive:
        return archive.read("word/document.xml")


def test_dataset_write_report_file_uses_shipped_renderer():
    tool, _ = _make_tool(output_format="docx")
    markdown = "## 摘要\nWEEKLY-REPORT-PROBE"
    filename, blob = tool._report_file("2026-W33", markdown)
    assert filename == weekly_report_filename("2026-W33", "docx")
    assert _word_document(blob) == _word_document(render_weekly_report(markdown, "docx"))
    assert filename.endswith(".docx")
    assert blob[:2] == b"PK"


def test_dataset_write_report_file_rejects_bad_week():
    tool, _ = _make_tool()
    with pytest.raises(ValueError):
        tool._report_file("not-a-week", "body")


def test_dataset_write_seafile_uploads_converted_bytes(monkeypatch):
    tool, _ = _make_tool(output_format="pdf")
    markdown = "## 摘要\nWEEKLY-REPORT-PROBE"
    filename, blob = tool._report_file("2026-W33", markdown)

    captured = {}

    class FakeClient:
        def __init__(self, *args, **kwargs):
            captured["client_args"] = (args, kwargs)

        def list_libraries(self):
            return [{"id": "week-id", "name": "周报"}]

        def upsert_file(self, repo_id, path, name, content, content_type=None):
            captured["upsert"] = {
                "repo_id": repo_id,
                "path": path,
                "name": name,
                "content": content,
                "content_type": content_type,
            }
            return {"action": "created", "path": f"{path.rstrip('/')}/{name}"}

    fake_connector = SimpleNamespace(
        id="conn-1",
        source="seafile",
        config={"seafile_url": "http://seafile", "credentials": {"seafile_token": "tok"}},
    )

    class FakeConnectorService:
        @staticmethod
        def accessible(connector_id, tenant_id):
            return connector_id == "conn-1" and tenant_id == "tenant-1"

        @staticmethod
        def get_by_id(connector_id):
            return True, fake_connector

    import api.db.services.connector_service as connector_mod
    import agent.tools.dataset_write as dw

    monkeypatch.setattr(connector_mod, "ConnectorService", FakeConnectorService)
    monkeypatch.setattr(dw, "SeafileClient", FakeClient)

    result = tool._write_seafile(filename, blob)
    assert result["action"] == "created"
    assert captured["upsert"]["name"] == filename
    assert captured["upsert"]["content"] == blob
    assert captured["upsert"]["repo_id"] == "week-id"
    assert captured["upsert"]["path"] == "/"
    assert captured["upsert"]["content_type"] == "application/pdf"


def test_dataset_write_invoke_publishes_chosen_format(monkeypatch):
    tool, outputs = _make_tool(output_format="docx")
    markdown = "## 摘要\nWEEKLY-REPORT-PROBE"
    expected_name = weekly_report_filename("2026-W33", "docx")
    expected_blob = render_weekly_report(markdown, "docx")
    uploaded = {}

    class FakeKBService:
        @staticmethod
        def accessible(dataset_id, tenant_id):
            return True

        @staticmethod
        def get_by_id(dataset_id):
            return True, SimpleNamespace(id=dataset_id)

    class FakeDocService:
        @staticmethod
        def query(**kwargs):
            return []

        @staticmethod
        def get_by_id(doc_id):
            return True, SimpleNamespace(id=doc_id, to_dict=lambda: {"id": doc_id})

        @staticmethod
        def update_by_id(doc_id, payload):
            return True

        @staticmethod
        def run(tenant_id, doc, extra):
            return None

    class FakeMeta:
        @staticmethod
        def update_document_metadata(doc_id, meta):
            uploaded["meta"] = meta

    class FakeFileService:
        @staticmethod
        def upload_document(kb, files, tenant_id):
            upload = files[0]
            uploaded["filename"] = upload.filename
            uploaded["blob"] = upload.read()
            return [], [({"id": "doc-1"}, None)]

    import api.db.services.document_service as doc_mod
    import api.db.services.doc_metadata_service as meta_mod
    import api.db.services.file_service as file_mod
    import api.db.services.knowledgebase_service as kb_mod

    monkeypatch.setattr(kb_mod, "KnowledgebaseService", FakeKBService)
    monkeypatch.setattr(doc_mod, "DocumentService", FakeDocService)
    monkeypatch.setattr(meta_mod, "DocMetadataService", FakeMeta)
    monkeypatch.setattr(file_mod, "FileService", FakeFileService)
    from common import settings
    monkeypatch.setattr(settings, "STORAGE_IMPL", SimpleNamespace(put=lambda *_args: None))
    monkeypatch.setattr(tool, "_write_seafile", lambda filename, content: {"action": "created", "path": f"/周报/{filename}"})

    result = tool._invoke(week_id="2026-W33", content=markdown)
    assert result["filename"] == expected_name
    assert result["output_format"] == "docx"
    assert uploaded["filename"] == expected_name
    assert _word_document(uploaded["blob"]) == _word_document(expected_blob)
    assert uploaded["meta"]["output_format"] == "docx"
    assert outputs["json"]["filename"] == expected_name


@pytest.mark.parametrize("fault", ["daily", "production", "week", "review", "person"])
def test_weekly_release_rejects_missing_inputs_before_publication(fault):
    tool, _ = _make_tool(output_format="pdf")
    tool._param.daily_data = "daily"
    tool._param.production_data = "production"
    tool._param.final_review = "review"
    window = {"week_id": "2026-W33", "start": "2026-08-10T00:00:00+08:00", "end": "2026-08-16T23:59:59.999999+08:00"}
    data = {
        "daily": {**window, "timezone": "Asia/Shanghai", "coverage_status": "complete", "expected_count": 1,
                  "daily_entries": [{"author": "甲", "date": "2026-08-10"}]},
        "production": {**window, "coverage_status": "complete"},
        "review": {"passed": True},
    }
    tool._canvas.get_variable_value = data.get
    good_content = (
        "# 2026-W33 生产经营周报\n\n### 人员日报汇总\n"
        "| 人员 | 日期 | 进展或阻塞 | MES 对照 |\n| --- | --- | --- | --- |\n"
        "| 甲 | 2026-08-10 | 已核对日报 | 同周核对 |"
    )
    tool._check_weekly_release("2026-W33", good_content)
    if fault == "daily":
        data["daily"]["coverage_status"] = "blocked"
    elif fault == "production":
        data["production"]["coverage_status"] = "partial"
    elif fault == "week":
        data["production"]["end"] = "2026-08-15T00:00:00+08:00"
    elif fault == "review":
        data["review"] = {"passed": False}
    else:
        good_content = good_content.replace("甲", "乙")
    with pytest.raises(ValueError):
        tool._check_weekly_release("2026-W33", good_content)


def test_seafile_failure_restores_the_previous_knowledge_base_report(monkeypatch):
    from api.db.services import document_service, file_service
    from common import settings

    tool, _ = _make_tool(output_format="pdf")
    existing = SimpleNamespace(id="report", location="report.pdf", size=3, content_hash="previous")
    kb = SimpleNamespace(id="kb", tenant_id="tenant")
    blobs = {(kb.id, existing.location): b"old"}

    def upload(kb, targets, tenant_id):
        assert targets[0].id == existing.id
        blobs[kb.id, existing.location] = targets[0].read()
        return [], [({"id": existing.id, "location": existing.location}, None)]

    def fail_mirror(*_args):
        raise OSError("unreachable")

    storage = SimpleNamespace(
        put=lambda bucket, key, blob, *_: blobs.__setitem__((bucket, key), blob),
        get=lambda bucket, key: blobs.get((bucket, key)),
        rm=lambda bucket, key: blobs.pop((bucket, key), None),
    )
    metadata = MagicMock(return_value=True)
    monkeypatch.setattr(settings, "STORAGE_IMPL", storage)
    monkeypatch.setattr(file_service.FileService, "upload_document", upload)
    monkeypatch.setattr(document_service.DocumentService, "update_by_id", metadata)
    monkeypatch.setattr(tool, "_write_seafile", fail_mirror)
    with pytest.raises(OSError, match="unreachable"):
        tool._publish_files(kb, "weekly-report-2026-W33.pdf", b"new", "tenant", existing, verify_storage=True)
    assert blobs == {(kb.id, existing.location): b"old"}
    metadata.assert_called_once_with(existing.id, {"size": 3, "content_hash": "previous"})
