from datetime import datetime
from zoneinfo import ZoneInfo

from common.data_source.postgres_weekly_snapshot import extract_weekly_mes_data, format_weekly_mes_data, references_in_daily_entries
from common.data_source.seafile_week import WeekWindow, resolve_week


def _window() -> WeekWindow:
    tz = ZoneInfo("Asia/Shanghai")
    return WeekWindow(
        week_id="2026-W28",
        start=datetime(2026, 7, 6, tzinfo=tz),
        end=datetime(2026, 7, 12, 23, 59, 59, tzinfo=tz),
        previous_week_id="2026-W27",
        timezone="Asia/Shanghai",
    )


def test_extracts_only_week_rows_from_profile_tables():
    dump = """-- PostgreSQL database dump
COPY public.prod_req (dbid, bzid, name_zh, batch, num, start_time, crt_time, type, stat_code) FROM stdin;
1\tP-1\t动车组\tB1\t12.5\t2026-07-08 09:00:00+08\t2026-07-01 09:00:00+08\t生产\tRUNNING
2\tP-2\t车体\tB2\t3\t2026-06-20 09:00:00+08\t2026-06-20 09:00:00+08\t生产\tDONE
\\.
COPY public.iot_evt (dbid, obj_ver, iot_node_dbid, sub_id, tag_id, type, trans_time) FROM stdin;
1\t1\t2\tS1\tT1\tENTER\t2026-07-09 10:30:00+08
\\.
"""
    result = extract_weekly_mes_data(dump.splitlines(keepends=True), _window(), sample_limit=2)
    assert result["weekly_rows"] == 2
    tables = {table["table"]: table for table in result["tables"]}
    assert tables["prod_req"]["rows"] == 1
    assert tables["prod_req"]["sums"]["num"] == "12.5"
    assert tables["prod_req"]["groups"]["stat_code"] == {"RUNNING": 1}
    assert tables["iot_evt"]["groups"]["type"] == {"ENTER": 1}
    summary = format_weekly_mes_data(result)
    assert result["coverage_status"] == "partial"
    assert "seg_req" in result["data_quality"]["missing_tables"]
    assert "本周生产业务摘要" in summary
    assert "生产任务计划" in summary and "07-08 1条" in summary
    assert all(term not in summary for term in ("prod_req", "stat_code", "RUNNING", "iot_evt", "time_fields"))


def test_matches_explicit_order_and_batch_only_inside_the_report_week():
    entries = [{"author": "甲", "date": "2026-07-08", "files": [{"path": "/a.md", "content": "工单 MO-001，批次 B-3，批次 B-4。"}]}]
    dump = """COPY public.prod_req (start_time, bzid, batch) FROM stdin;
2026-07-08 10:00:00+08\tMO-001\tB-3
2026-07-15 10:00:00+08\tMO-001\tB-4
\\.
"""
    output = extract_weekly_mes_data(dump.splitlines(keepends=True), _window(), references=references_in_daily_entries(entries))
    matched = {item["identifier"]: item for item in output["daily_report_comparison"]}
    assert matched["mo-001"]["matches"] == [{"activity": "生产任务计划", "date": "2026-07-08", "rows": 1}]
    assert matched["b-3"]["sources"] == [{"author": "甲", "date": "2026-07-08", "path": "/a.md"}]
    assert matched["b-4"]["matches"] == []


def test_ignores_sql_outside_copy_and_counts_malformed_rows():
    dump = """CREATE FUNCTION malicious() RETURNS void AS $$ BEGIN RAISE NOTICE 'never'; END $$ LANGUAGE plpgsql;
COPY public.prod_req (dbid, start_time, crt_time, stat_code, type, num, bzid, name_zh, batch) FROM stdin;
broken
\\.
"""
    result = extract_weekly_mes_data(dump.splitlines(keepends=True), _window())
    assert result["weekly_rows"] == 0
    assert result["malformed_rows"] == 1


def test_sunday_fractional_seconds_are_included_and_next_week_is_excluded():
    window = resolve_week(now=datetime(2026, 11, 16, tzinfo=ZoneInfo("Asia/Shanghai")), query="2026-W28")
    dump = "COPY public.prod_req (start_time, num) FROM stdin;\n2026-07-12 23:59:59.999999+08\t2\n2026-07-13 00:00:00+08\t3\n\\.\n"
    result = extract_weekly_mes_data(dump.splitlines(), window)
    assert result["weekly_rows"] == 1
    assert result["tables"][0]["sums"]["num"] == "2"


def test_missing_numeric_values_do_not_become_zero_and_invalid_years_are_flagged():
    dump = "COPY public.prod_req (start_time, num) FROM stdin;\n2026-07-08 09:00:00+08\t\\N\n2444-07-08 09:00:00+08\t5\n2026-07-08 10:00:00+08\tNaN\n\\.\n"
    result = extract_weekly_mes_data(dump.splitlines(), _window())
    assert result["weekly_rows"] == 2
    assert result["tables"][0]["sums"]["num"] is None
    assert result["tables"][0]["numeric_quality"]["num"] == {"missing": 1, "invalid": 1}
    assert result["data_quality"]["implausible_time_rows"] == {"prod_req": 1}


def test_missing_source_is_not_reported_as_zero_production():
    text = format_weekly_mes_data({"coverage_status": "skipped", "weekly_rows": 0})
    assert "0 条" not in text
    assert "数据未取得" in text


def test_business_summary_keeps_missing_inspection_conclusions_distinct_from_rejection():
    payload = {"tables": [{
        "table": "tblwipqcitemdetail_zqrail", "label": "质量检测", "rows": 2,
        "groups": {"qcresult": {"未填写": 2}, "qctype": {"BJJC": 2}},
        "daily_rows": {"2026-07-08": 2},
    }]}
    summary = format_weekly_mes_data(payload)
    assert "未取得明确检验结论" in summary
    assert "暂不能判断产品是否可放行" in summary
    assert "不合格" not in summary
    assert all(term not in summary for term in ("tblwipqcitemdetail_zqrail", "qcresult", "BJJC"))
