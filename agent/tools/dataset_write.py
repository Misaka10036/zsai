#
#  Copyright 2026 The InfiniFlow Authors. All Rights Reserved.
#
#  Licensed under the Apache License, Version 2.0 (the "License");
#  you may not use this file except in compliance with the License.
#  You can obtain a copy of the License at
#
#      http://www.apache.org/licenses/LICENSE-2.0
#
#  Unless required by applicable law or agreed to in writing, software
#  distributed under the License is distributed on an "AS IS" BASIS,
#  WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
#  See the License for the specific language governing permissions and
#  limitations under the License.
#
from __future__ import annotations

import logging
import json
import os
import re
from abc import ABC
from typing import Any

from agent.tools.base import ToolBase, ToolMeta, ToolParamBase
from common.connection_utils import timeout
from common import settings
from common.misc_utils import get_uuid
from common.constants import TaskStatus
from common.data_source.seafile_client import SeafileClient
from common.data_source.seafile_week import (
    WEEK_ID_RE,
    completed_daily_window,
    normalize_weekly_output_format,
    resolve_library_id,
    seafile_publish_configured,
    weekly_report_content_type,
    weekly_report_filename,
)
from common.data_source.weekly_report import render_weekly_report

logger = logging.getLogger(__name__)

FILENAME_RE = re.compile(r"^weekly-report-\d{4}-W\d{2}\.(md|docx|pdf)$")


class _MemoryUpload:
    def __init__(self, filename: str, blob: bytes, doc_id: str | None = None):
        self.filename = filename
        self._blob = blob
        if doc_id:
            self.id = doc_id

    def read(self) -> bytes:
        return self._blob


class DatasetWriteParam(ToolParamBase):
    def __init__(self):
        self.meta: ToolMeta = {
            "name": "write_my_dataset",
            "description": "Write the generated weekly report markdown into the configured dataset. Filename is computed from week_id.",
            "parameters": {
                "content": {
                    "type": "string",
                    "description": "Weekly report markdown.",
                    "default": "",
                    "required": False,
                },
                "week_id": {
                    "type": "string",
                    "description": "ISO week id such as 2026-W33.",
                    "default": "",
                    "required": False,
                },
            },
        }
        super().__init__()
        self.dataset_ids: list[str] = []
        self.kb_ids: list[str] = []
        self.publish_policy = "auto"
        self.language = "zh"
        self.seafile_connector_id = ""
        self.seafile_repo_id = ""
        self.seafile_path = ""
        self.output_format = "md"
        self.production_data = ""
        self.daily_data = ""
        self.final_review = ""

    def check(self):
        policy = (self.publish_policy or "auto").lower()
        if policy not in {"auto", "draft"}:
            raise ValueError("publish_policy must be auto or draft")
        self.output_format = normalize_weekly_output_format(getattr(self, "output_format", "md"))

    def get_input_form(self) -> dict[str, dict]:
        return {
            "content": {"name": "Content", "type": "line", "optional": True},
            "week_id": {"name": "Week id", "type": "line", "optional": True},
        }


class DatasetWrite(ToolBase, ABC):
    component_name = "DatasetWrite"

    @property
    def _dataset_ids(self) -> list[str]:
        return self._param.dataset_ids or getattr(self._param, "kb_ids", None) or []

    def _resolve_dataset_id(self) -> str:
        from api.db.services.knowledgebase_service import KnowledgebaseService

        ids = [i for i in self._dataset_ids if i]
        if len(ids) != 1:
            raise ValueError("DatasetWrite requires exactly one dataset_id.")
        dataset_id = ids[0]
        if "@" in dataset_id:
            dataset_id = str(self._canvas.get_variable_value(dataset_id) or dataset_id)
        tenant_id = self._canvas.get_tenant_id()
        if not KnowledgebaseService.accessible(dataset_id, tenant_id):
            raise PermissionError("Weekly-report dataset is not accessible to this canvas owner.")
        return dataset_id

    def _resolve_text(self, value: Any) -> str:
        text = "" if value is None else str(value).strip()
        if text.startswith("{") or "@" in text:
            text = str(self._canvas.get_variable_value(text) or "").strip()
        return text

    def _write_seafile(self, filename: str, content: bytes) -> dict[str, Any] | None:
        repo = self._resolve_text(getattr(self._param, "seafile_repo_id", ""))
        path = self._resolve_text(getattr(self._param, "seafile_path", ""))
        if not seafile_publish_configured(repo, path):
            return None
        connector_id = self._resolve_text(getattr(self._param, "seafile_connector_id", ""))
        from api.db.services.connector_service import ConnectorService

        tenant_id = self._canvas.get_tenant_id()
        connector = None
        if connector_id:
            if not ConnectorService.accessible(connector_id, tenant_id):
                raise PermissionError("Seafile connector is not accessible to this canvas owner.")
            ok, connector = ConnectorService.get_by_id(connector_id)
            if not ok:
                raise ValueError(f"Seafile connector {connector_id} was not found.")
        else:
            for row in ConnectorService.query(tenant_id=tenant_id, source="seafile") or []:
                connector = row
                break
        if connector is None:
            raise ValueError("已填写 Seafile 资料库和路径，但没有可用的 Seafile 数据源。")
        source = (getattr(connector, "source", "") or "").lower()
        if source != "seafile":
            raise ValueError(f"Connector {getattr(connector, 'id', '')} is source={source!r}, expected seafile.")
        config = connector.config or {}
        credentials = config.get("credentials") or {}
        client = SeafileClient(
            config.get("seafile_url") or "",
            token=credentials.get("seafile_token") or config.get("seafile_token"),
            repo_token=credentials.get("repo_token") or config.get("repo_token"),
            download_hosts=list(config.get("download_hosts") or []),
        )
        repo_id = resolve_library_id(client.list_libraries(), repo)
        uploaded = client.upsert_file(
            repo_id,
            path,
            filename,
            content,
            content_type=weekly_report_content_type(self._output_format()),
        )
        uploaded["repo_id"] = repo_id
        return uploaded

    def _output_format(self) -> str:
        return normalize_weekly_output_format(getattr(self._param, "output_format", "md"))

    def _report_file(self, week_id: str, content: Any) -> tuple[str, bytes]:
        if content is None:
            content = ""
        if not isinstance(content, str):
            content = str(content)
        fmt = self._output_format()
        filename = weekly_report_filename(week_id, fmt)
        if not FILENAME_RE.fullmatch(filename):
            raise ValueError(f"computed filename rejected: {filename}")
        data = self._param.production_data
        if isinstance(data, str) and data:
            data = self._canvas.get_variable_value(data)
            if isinstance(data, str):
                data = json.loads(data)
        if data and not isinstance(data, dict):
            raise ValueError("DatasetWrite production_data must resolve to a JSON object.")
        return filename, render_weekly_report(content, fmt, production_data=data or None)

    def _check_weekly_release(self, week_id: str, content: str) -> None:
        daily = self._canvas.get_variable_value(self._param.daily_data)
        window = completed_daily_window(daily)
        production = self._canvas.get_variable_value(self._param.production_data)
        if not isinstance(production, dict) or production.get("coverage_status") != "complete":
            raise ValueError("生产数据覆盖未通过，不能发布周报。")
        if week_id != window.week_id or any(production.get(key) != daily[key] for key in ("week_id", "start", "end")):
            raise ValueError("日报和生产库的统计窗口不一致，不能发布周报。")
        review = self._canvas.get_variable_value(self._param.final_review)
        if not isinstance(review, dict) or review.keys() != {"passed"} or review["passed"] is not True:
            raise ValueError("周报终稿复核未通过，不能发布周报。")
        if not isinstance(content, str) or not content.strip() or week_id not in content.splitlines()[0]:
            raise ValueError("周报终稿缺少有效的报告周标题。")
        expected = {(entry["author"], entry["date"]) for entry in daily["daily_entries"]}
        sections = re.split(r"(?m)^#{1,6}\s+", content)
        roster = next((section for section in sections if section.splitlines() and section.splitlines()[0].strip() == "人员日报汇总"), "")
        rows = [line.strip() for line in roster.splitlines() if line.strip().startswith("|")]
        if len(rows) < 3 or not re.fullmatch(r"\|(?:\s*:?-{3,}:?\s*\|){4}", rows[1]):
            raise ValueError("人员日报汇总缺少有效的 Markdown 表格。")
        actual = []
        for line in rows[2:]:
            cells = [cell.strip() for cell in re.split(r"(?<!\\)\|", line.strip("|"))]
            if len(cells) != 4 or not all(cells):
                raise ValueError("人员日报汇总缺少进展、阻塞或 MES 对照。")
            actual.append((cells[0], cells[1]))
        if set(actual) != expected or len(actual) != len(expected):
            raise ValueError("终稿的人员日报汇总未覆盖正确的人员和日期，不能发布周报。")

    def _publish_files(self, kb, filename, blob, tenant_id, existing, *, verify_storage=False):
        from api.db.services.document_service import DocumentService
        from api.db.services.file_service import FileService

        doc_id = existing.id if existing else get_uuid()
        previous = None
        if existing:
            previous = settings.STORAGE_IMPL.get(kb.id, existing.location)
            if previous is None:
                raise RuntimeError("旧周报无法备份，已停止覆盖。")
        attachment_id = get_uuid()
        settings.STORAGE_IMPL.put(tenant_id, attachment_id, blob)
        try:
            if verify_storage and settings.STORAGE_IMPL.get(tenant_id, attachment_id) != blob:
                raise RuntimeError("无法读回生成的周报附件。")
            target = _MemoryUpload(filename, blob, doc_id=doc_id)
            if previous != blob:
                errors, uploads = FileService.upload_document(kb, [target], tenant_id)
                if errors or not uploads:
                    raise RuntimeError("; ".join(errors) if errors else "写入周报知识库失败。")
                doc, _ = uploads[0]
                doc_id = doc["id"] if isinstance(doc, dict) else doc.id
                if verify_storage:
                    location = doc["location"] if isinstance(doc, dict) else doc.location
                    if settings.STORAGE_IMPL.get(kb.id, location) != blob:
                        raise RuntimeError("无法从知识库读回所生成的周报。")
            seafile = self._write_seafile(filename, blob)
        except Exception:
            try:
                if existing and previous != blob:
                    settings.STORAGE_IMPL.put(kb.id, existing.location, previous, kb.tenant_id)
                    restored = DocumentService.update_by_id(existing.id, {"size": existing.size, "content_hash": existing.content_hash})
                    if not restored or settings.STORAGE_IMPL.get(kb.id, existing.location) != previous:
                        raise RuntimeError("无法读回回滚后的知识库周报。")
                elif not existing:
                    found, document = DocumentService.get_by_id(doc_id)
                    if found and document.kb_id == kb.id:
                        errors = FileService.delete_docs([doc_id], tenant_id)
                        if errors:
                            raise RuntimeError(errors)
            except Exception as rollback_error:
                raise RuntimeError("周报发布失败且知识库回滚失败，需要检查两处文件版本。") from rollback_error
            finally:
                settings.STORAGE_IMPL.rm(tenant_id, attachment_id)
            raise
        return doc_id, attachment_id, seafile

    def _resolve_week_id(self, kwargs: dict[str, Any]) -> str:
        week_id = (kwargs.get("week_id") or getattr(self._param, "week_id", "") or "").strip()
        if "@" in week_id or week_id.startswith("{"):
            week_id = str(self._canvas.get_variable_value(week_id) or "")
        if not WEEK_ID_RE.fullmatch(week_id):
            raise ValueError(f"DatasetWrite week_id must look like YYYY-Www, got {week_id!r}")
        return week_id

    @timeout(int(os.environ.get("COMPONENT_EXEC_TIMEOUT", 120)))
    def _invoke(self, **kwargs):
        if self.check_if_canceled("DatasetWrite processing"):
            return

        policy = (self._param.publish_policy or "auto").lower()
        if policy == "draft":
            result = {"action": "skipped", "reason": "publish_policy=draft"}
            self.set_output("json", result)
            self.set_output("formalized_content", "DatasetWrite skipped (draft).")
            return result

        lock = None
        try:
            from api.db.services.document_service import DocumentService
            from api.db.services.doc_metadata_service import DocMetadataService
            from api.db.services.knowledgebase_service import KnowledgebaseService

            dataset_id = self._resolve_dataset_id()
            week_id = self._resolve_week_id(kwargs)
            content = kwargs.get("content")
            guarded = bool(self._param.daily_data or self._param.final_review)
            if guarded:
                self._check_weekly_release(week_id, content)
            filename, blob = self._report_file(week_id, content)
            fmt = self._output_format()

            ok, kb = KnowledgebaseService.get_by_id(dataset_id)
            if not ok:
                raise ValueError(f"Dataset {dataset_id} was not found.")
            tenant_id = self._canvas.get_tenant_id()
            if guarded:
                from rag.utils.redis_conn import RedisDistributedLock
                report_lock = RedisDistributedLock(f"weekly-report:{tenant_id}:{filename}", timeout=int(os.environ.get("COMPONENT_EXEC_TIMEOUT", 120)) + 60)
                if not report_lock.acquire():
                    raise ValueError("同一周报正在发布，请等待后重试。")
                lock = report_lock

            existing = list(DocumentService.query(name=filename, kb_id=dataset_id))
            if len(existing) > 1:
                raise RuntimeError(f"ambiguous_name: {len(existing)} documents named {filename} in dataset {dataset_id}")

            doc_id, attachment_id, seafile = self._publish_files(
                kb, filename, blob, tenant_id, existing[0] if existing else None, verify_storage=guarded
            )
            DocMetadataService.update_document_metadata(
                doc_id,
                {
                    "week_id": week_id,
                    "language": self._param.language or "zh",
                    "kind": "weekly_report",
                    "output_format": fmt,
                },
            )
            ok, fresh = DocumentService.get_by_id(doc_id)
            if ok:
                DocumentService.update_by_id(
                    doc_id,
                    {
                        "run": TaskStatus.UNSTART.value,
                        "progress": 0,
                        "progress_msg": "",
                    },
                )
                ok, fresh = DocumentService.get_by_id(doc_id)
                DocumentService.run(tenant_id, fresh.to_dict(), {})

            result = {
                "action": "replaced" if existing else "created",
                "document_id": doc_id,
                "filename": filename,
                "week_id": week_id,
                "dataset_id": dataset_id,
                "output_format": fmt,
                "ingest": "queued",
            }
            if seafile:
                result["seafile"] = seafile
                summary = f"Wrote {filename} ({result['action']}). Seafile {seafile.get('path')} ({seafile.get('action')})."
            else:
                result["seafile"] = {"action": "skipped"}
                summary = f"Wrote {filename} ({result['action']})."
            result["download_url"] = f"/api/v1/agents/attachments/{attachment_id}/download?ext={fmt}&filename={filename}"
            result["attachment_id"] = attachment_id
            summary += f" [下载报告]({result['download_url']})"
            self.set_output("json", result)
            self.set_output("formalized_content", summary)
            return result
        except Exception as exc:
            logger.exception("DatasetWrite failed")
            self.set_output("_ERROR", str(exc))
            self.set_output("json", {"action": "error", "error": str(exc)})
            self.set_output("formalized_content", "")
            return str(exc)
        finally:
            if lock is not None:
                lock.release()
