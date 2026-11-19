import base64
from io import BytesIO
from zipfile import ZipFile

import pdfplumber
from PIL import Image
from pypdf import PdfReader

from common.data_source.weekly_report import render_weekly_report, weekly_report_evidence


def _image_uri():
    output = BytesIO()
    Image.new("RGB", (80, 40), "navy").save(output, "PNG")
    return "data:image/png;base64," + base64.b64encode(output.getvalue()).decode()


def test_report_evidence_builds_exact_person_and_date_rows_from_source():
    daily = {
        "week_id": "2026-W44", "received_count": 1,
        "daily_entries": [{"author": "验收甲", "date": "2026-10-26",
                           "files": [{"content": "# 日报\n登记执行，待质量结论。"}]}],
    }
    database = {
        "start": "2026-10-26", "end": "2026-11-01", "tables": [],
        "source": {"type": "postgresql", "read_at": "2026-11-19T06:00:00Z"},
        "daily_report_comparison": [{"kind": "order", "identifier": "mo-001",
                                     "sources": [{"author": "验收甲", "date": "2026-10-26"}],
                                     "matches": [{"date": "2026-10-27", "activity": "任务计划", "rows": 1}]}],
    }
    evidence, notes = weekly_report_evidence(daily, database, simulated=True)
    assert "收到 1 份可读日报" in evidence
    assert "| 验收甲 | 2026-10-26 | 登记执行，待质量结论。 | 工单 MO-001（同周其他日期有记录（2026-10-27）） |" in evidence
    assert "模拟日报与模拟 MES 验收" in evidence
    assert "PostgreSQL 按周只读查询" in notes and "2026-11-19T06:00:00Z" in notes


def test_pdf_wraps_long_chinese_and_embeds_markdown_image():
    content = "# 生产周报\n\n" + "长段落应在页面内自动换行。" * 90 + f"\n\n![统计图]({_image_uri()})\n\n| 项目 | 数值 |\n|---|---|\n| 任务 | 12 |"
    blob = render_weekly_report(content, "pdf")
    reader = PdfReader(BytesIO(blob))
    assert sum(len(page.images) for page in reader.pages) == 1
    with pdfplumber.open(BytesIO(blob)) as pdf:
        assert all(35 <= char["x0"] and char["x1"] < page.width - 35 for page in pdf.pages for char in page.chars)
        assert "长段落" in "".join(page.extract_text() or "" for page in pdf.pages)


def test_docx_has_native_table_and_image():
    blob = render_weekly_report(f"# 周报\n\n![图]({_image_uri()})\n\n| 类别 | 数值 |\n|---|---|\n| 检测 | 9 |", "docx")
    with ZipFile(BytesIO(blob)) as archive:
        assert any(name.startswith("word/media/") for name in archive.namelist())
        assert "<w:tbl>" in archive.read("word/document.xml").decode()


def test_business_charts_follow_analysis_without_raw_database_appendix():
    data = {"week_id": "2026-W26", "start": "2026-06-22T00:00:00+08:00", "end": "2026-06-28T23:59:59.999999+08:00", "tables": [
        {"table": "seg_req", "label": "工序计划", "rows": 12, "daily_rows": {"2026-06-22": 12}, "groups": {"stat_code": {"PUBLISHED": 12}}},
        {"table": "tblwipqcitemdetail_zqrail", "label": "质量检测", "rows": 9, "daily_rows": {"2026-06-22": 9}, "groups": {"qcresult": {"未填写": 9}}},
        {"table": "iot_evt", "label": "物联网事件", "rows": 5, "daily_rows": {"2026-06-22": 5}},
    ]}
    content = "# 生产经营周报\n\n## 一、本周结论\n\n优先取得检验结论。\n\n## 二、生产安排与执行\n\n核查生产节奏。\n\n## 三、质量与放行\n\n检验结论尚未取得。\n\n## 四、设备与运行保障\n\n核查采集连续性。\n\n## 五、下周行动\n\n补齐放行依据。"
    blob = render_weekly_report(content, "pdf", data)
    reader = PdfReader(BytesIO(blob))
    assert len(reader.pages) == 5
    assert [len(page.images) for page in reader.pages] == [0, 1, 1, 1, 0]
    text = "".join(page.extract_text() for page in reader.pages)
    assert all(raw not in text for raw in ("seg_req", "qcresult", "PUBLISHED", "numeric_quality", "生产事实记录构成"))
    assert "检验结论尚未取得" in text
    assert "补齐放行依据" in text


def test_status_codes_alone_do_not_become_quality_or_completion_charts():
    data = {"start": "2026-06-22", "end": "2026-06-28", "tables": [{"table": "seg_req", "rows": 12, "groups": {"stat_code": {"COMPLETED": 12}}}]}
    reader = PdfReader(BytesIO(render_weekly_report("# 周报\n\n暂缺可解释的经营指标。", "pdf", data)))
    assert sum(len(page.images) for page in reader.pages) == 0
    assert "COMPLETED" not in "".join(page.extract_text() for page in reader.pages)


def test_markdown_is_preserved_and_external_images_are_not_fetched():
    content = "# 周报\n\n事实不变"
    assert render_weekly_report(content, "md") == content.encode()
    assert render_weekly_report("![不可访问](http://127.0.0.1:1/private)", "pdf").startswith(b"%PDF")


def test_direct_database_report_labels_its_read_time_without_claiming_a_snapshot():
    data = {"start": "2026-07-06", "end": "2026-07-12", "source": {"type": "postgresql", "read_at": "2026-07-13T08:00:00+00:00"}, "tables": []}
    reader = PdfReader(BytesIO(render_weekly_report("# 生产经营周报\n\n按所选周统计。", "pdf", data)))
    text = "".join(page.extract_text() for page in reader.pages)
    assert "PostgreSQL 按周查询" in text
    assert "2026-07-13T08:00:00+00:00" in text
    assert "历史资料" not in text
    assert "历史统计" not in text
