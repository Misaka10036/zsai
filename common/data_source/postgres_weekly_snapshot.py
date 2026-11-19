"""Shared weekly MES statistics and streaming PostgreSQL dump reader."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable
from datetime import datetime
from decimal import Decimal, InvalidOperation

from common.data_source.seafile_week import WeekWindow

COPY_RE = re.compile(r'^COPY (?:"public"|public)\."?([a-zA-Z_][a-zA-Z_0-9]*)"? \((.*)\) FROM stdin;$')
REPORT_REFERENCE_RE = re.compile(r"(工单|任务编号|批次|批号)(?:号|编号)?\s*[:：#]?\s*([A-Za-z0-9][A-Za-z0-9_.-]{0,63})", re.IGNORECASE)
MES_REFERENCE_FIELDS = {
    "prod_req": {"order": ("bzid",), "lot": ("batch",)},
    "seg_req": {"lot": ("batch",)},
    "seg_rep": {"lot": ("batch",)},
    "tblwipqcitemdetail_zqrail": {"lot": ("lotno",)},
}


def references_in_daily_entries(entries: list[dict]) -> dict[tuple[str, str], list[dict]]:
    references = {}
    for entry in entries:
        for item in entry["files"]:
            for match in REPORT_REFERENCE_RE.finditer(item["content"]):
                label, identifier = match.groups()
                kind = "lot" if label in {"批次", "批号"} else "order"
                key = (kind, identifier.rstrip(".").casefold())
                source = {"author": entry["author"], "date": entry["date"], "path": item["path"]}
                sources = references.setdefault(key, [])
                if source not in sources:
                    sources.append(source)
    return references

# The profile matches dls_mes_20260708235901.sql.  Keep the selection small:
# these tables contain the production facts useful in a weekly report and all
# have a timestamp that can be filtered without joining the entire dump.
MES_WEEKLY_PROFILE = {
    "prod_req": {
        "time": ("start_time", "crt_time"),
        "groups": ("stat_code", "type"),
        "sums": ("num",),
        "sample": ("bzid", "name_zh", "batch", "num", "stat_code"),
        "label": "生产任务计划",
    },
    "seg_req": {
        "time": ("ear_start_time", "crt_time"),
        "groups": ("stat_code",),
        "sums": ("num",),
        "sample": ("bzid", "name_zh", "batch", "num", "stat_code"),
        "label": "工序计划",
    },
    "seg_rep": {
        "time": ("act_start_time", "act_end_time"),
        "groups": ("stat_code",),
        "sums": ("num",),
        "sample": ("bzid", "name_zh", "batch", "num", "stat_code"),
        "label": "工序实绩",
    },
    "prod_req_stat_rec": {
        "time": ("trans_time",),
        "groups": ("task_event", "stage"),
        "sums": (),
        "sample": ("prod_req_dbid", "ppl_name", "task", "task_event", "stage"),
        "label": "生产任务状态变化",
    },
    "tblwipqcitemdetail_zqrail": {
        "time": ("qcdate",),
        "groups": ("qcresult", "qctype"),
        "sums": (),
        "sample": ("productno", "lotno", "opno", "qcitem", "qcresult"),
        "label": "质量检测",
    },
    "meas_stat_rec": {
        "time": ("rec_time",),
        "groups": ("stat_code",),
        "sums": (),
        "sample": ("prod_rep_dbid", "seg_rep_dbid", "eqpt_loc_dbid", "stat_code"),
        "label": "量具状态",
    },
    "measuring_tools_data": {
        "time": ("start_time", "create_time"),
        "groups": ("status", "train_type"),
        "sums": (),
        "sample": ("orderid", "rulerid", "mes_name", "inputvalue", "status"),
        "label": "量具测量",
    },
    "iot_evt": {
        "time": ("trans_time",),
        "groups": ("type",),
        "sums": (),
        "sample": ("sub_id", "tag_id", "type"),
        "label": "物联网事件",
    },
    "iot_evt_prod": {
        "time": ("in_time", "out_time"),
        "groups": ("type",),
        "sums": ("duration",),
        "sample": ("prod_req_dbid", "tag_id", "type", "duration"),
        "label": "产品围栏事件",
    },
    "oee_loss": {
        "time": ("start_time", "rec_time"),
        "groups": ("type",),
        "sums": ("dur", "qty_num"),
        "sample": ("oee_data_dbid", "type", "dur", "qty_num", "rate"),
        "label": "OEE 损失",
    },
}


def _unescape_copy(value: str) -> str | None:
    if value == r"\N":
        return None
    if "\\" not in value:
        return value
    escapes = {"b": "\b", "f": "\f", "n": "\n", "r": "\r", "t": "\t", "v": "\v", "\\": "\\"}
    return re.sub(r"\\([bfnrtv\\])", lambda match: escapes[match.group(1)], value)


def _parse_timestamp(value: str | None, window: WeekWindow) -> datetime | None:
    if not value:
        return None
    text = value.strip().replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        if re.fullmatch(r"[0-9]{14}", text):
            parts = [int(text[:4])] + [int(text[i:i + 2]) for i in range(4, 14, 2)]
        else:
            match = re.fullmatch(r"([0-9]{4})([-/])([0-9]{1,2})\2([0-9]{1,2})(?: ([0-9]{1,2}):([0-9]{1,2}):([0-9]{1,2}))?", text)
            if not match:
                return None
            parts = [int(match[i]) for i in (1, 3, 4)] + [int(match[i] or 0) for i in (5, 6, 7)]
        try:
            parsed = datetime(*parts)
        except ValueError:
            return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=window.start.tzinfo)
    return parsed.astimezone(window.start.tzinfo)


class _WeeklyMesAccumulator:
    """Apply one set of date, quantity and sampling rules to both readers."""

    def __init__(self, window: WeekWindow, sample_limit: int, references=None):
        self.window = window
        self.sample_limit = sample_limit
        self.tables = {
            name: {"label": spec["label"], "rows": 0, "groups": {field: Counter() for field in spec["groups"]}, "sums": {field: Decimal(0) for field in spec["sums"]}, "numeric_quality": {field: Counter() for field in spec["sums"]}, "daily_rows": Counter(), "samples": [], "time_fields": Counter()}
            for name, spec in MES_WEEKLY_PROFILE.items()
        }
        self.scanned_rows = 0
        self.malformed_rows = 0
        self.missing_time_rows = Counter()
        self.implausible_time_rows = Counter()
        self.references = references or {}
        self.reference_matches = {key: Counter() for key in self.references}

    def add_row(self, name, get_value):
        self.scanned_rows += 1
        spec = MES_WEEKLY_PROFILE[name]

        def value(field):
            raw = get_value(field)
            return None if raw is None else str(raw)

        occurred_at = None
        for field in spec["time"]:
            occurred_at = _parse_timestamp(value(field), self.window)
            if occurred_at is not None:
                break
        if occurred_at is None:
            self.missing_time_rows[name] += 1
            return
        if not 2000 <= occurred_at.year <= 2100:
            self.implausible_time_rows[name] += 1
            return
        if occurred_at < self.window.start or occurred_at > self.window.end:
            return
        result = self.tables[name]
        result["rows"] += 1
        result["daily_rows"][occurred_at.date().isoformat()] += 1
        result["time_fields"][field] += 1
        for kind, fields in MES_REFERENCE_FIELDS.get(name, {}).items():
            for field in fields:
                key = (kind, (value(field) or "").strip().casefold())
                if key in self.reference_matches:
                    self.reference_matches[key][name, occurred_at.date().isoformat()] += 1
        for field in spec["groups"]:
            result["groups"][field][str(value(field) or "未填写")] += 1
        for field in spec["sums"]:
            raw_number = value(field)
            if raw_number in (None, ""):
                result["numeric_quality"][field]["missing"] += 1
                continue
            try:
                number = Decimal(raw_number)
                if not number.is_finite():
                    raise InvalidOperation
                result["sums"][field] += number
                result["numeric_quality"][field]["valid"] += 1
                if number < 0:
                    result["numeric_quality"][field]["negative"] += 1
            except InvalidOperation:
                result["numeric_quality"][field]["invalid"] += 1
        if len(result["samples"]) < self.sample_limit:
            sample = {field: value(field) for field in spec["sample"] if value(field) not in (None, "")}
            sample["发生时间"] = occurred_at.isoformat()
            result["samples"].append(sample)

    def finish(self, observed_tables, *, quality_scope="all_profile_history"):
        payload_tables = []
        for name, result in self.tables.items():
            if not result["rows"]:
                continue
            payload_tables.append({
                "table": name, "label": result["label"], "rows": result["rows"],
                "groups": {field: dict(counter.most_common(20)) for field, counter in result["groups"].items()},
                "sums": {field: str(value) if result["numeric_quality"][field]["valid"] else None for field, value in result["sums"].items()},
                "numeric_quality": {field: dict(counts) for field, counts in result["numeric_quality"].items()},
                "daily_rows": dict(sorted(result["daily_rows"].items())),
                "time_fields": dict(result["time_fields"]),
                "time_priority": list(MES_WEEKLY_PROFILE[name]["time"]), "samples": result["samples"],
            })
        missing_tables = sorted(set(self.tables) - set(observed_tables))
        missing_time = sorted(
            name for name, columns in observed_tables.items()
            if not any(field in columns for field in MES_WEEKLY_PROFILE[name]["time"])
        )
        return {
            "week_id": self.window.week_id, "start": self.window.start.isoformat(), "end": self.window.end.isoformat(),
            "tables": payload_tables, "weekly_rows": sum(table["rows"] for table in payload_tables),
            "scanned_profile_rows": self.scanned_rows, "malformed_rows": self.malformed_rows,
            "coverage_status": "partial" if missing_tables or missing_time or self.malformed_rows else "complete" if payload_tables else "empty",
            "data_quality": {"scope": quality_scope, "missing_time_rows": dict(self.missing_time_rows), "implausible_time_rows": dict(self.implausible_time_rows), "missing_tables": missing_tables, "missing_time_columns": missing_time},
            "daily_report_comparison": [
                {
                    "kind": kind, "identifier": identifier, "sources": sources,
                    "matches": [
                        {"activity": MES_WEEKLY_PROFILE[table]["label"], "date": day, "rows": count}
                        for (table, day), count in sorted(self.reference_matches[kind, identifier].items())
                    ],
                }
                for (kind, identifier), sources in sorted(self.references.items())
            ],
        }


def extract_weekly_mes_data(lines: Iterable[str], window: WeekWindow, sample_limit: int = 8, *, references=None) -> dict:
    """Parse a pg_dump stream without executing it or retaining the full file."""
    accumulator = _WeeklyMesAccumulator(window, sample_limit, references)
    active_table = ""
    in_copy = False
    columns = []
    indexes = {}
    observed_tables = {}
    for raw_line in lines:
        line = raw_line.rstrip("\r\n")
        if not in_copy:
            match = COPY_RE.match(line)
            if not match:
                continue
            in_copy = True
            if match.group(1) in MES_WEEKLY_PROFILE:
                active_table = match.group(1)
                columns = [column.strip().strip('"') for column in match.group(2).split(",")]
                observed_tables[active_table] = columns
                indexes = {column: index for index, column in enumerate(columns)}
            continue
        if line == r"\.":
            in_copy = False
            active_table = ""
            continue
        if not active_table:
            continue
        values = line.split("\t")
        if len(values) != len(columns):
            accumulator.scanned_rows += 1
            accumulator.malformed_rows += 1
            continue

        def value(field, row_values=values, row_indexes=indexes):
            index = row_indexes.get(field)
            return _unescape_copy(row_values[index]) if index is not None else None

        accumulator.add_row(active_table, value)
    if in_copy and active_table:
        accumulator.malformed_rows += 1
    return accumulator.finish(observed_tables)


def format_weekly_mes_data(payload: dict) -> str:
    """Give report agents business facts while retaining technical details in JSON."""
    lines = [
        "## 本周生产业务摘要",
        f"统计日期：{payload.get('start', '')[:10]} 至 {payload.get('end', '')[:10]}",
    ]
    if payload.get("coverage_status") == "skipped":
        lines.append("未找到历史生产资料，已跳过生产数据；数据未取得，不能判断生产活动或产量。")
        return "\n".join(lines)
    if payload.get("error"):
        lines.append(f"生产数据读取失败：{payload['error']}")
        return "\n".join(lines)
    direct = payload.get("source", {}).get("type") == "postgresql"
    if direct:
        lines.append(f"资料性质：PostgreSQL 按周只读查询，读取时点 {payload['source'].get('read_at', '')}；这是指定周截至读取时点的统计，不代表持续实时监控。")
    else:
        lines.append("资料性质：历史快照统计，不代表实时生产。")
    lines.append("记录条数是各项业务的活动留痕，不能相加为产品数量，也不能将计划与执行条数相除为完成率。")
    if payload.get("coverage_status") == "partial":
        lines.append("覆盖说明：部分业务未取得可读取资料或可用业务日期，本次只能依据已取得的部分分析。")
    time_names = {
        "crt_time": "登记日期", "create_time": "登记日期", "start_time": "安排开始日期",
        "ear_start_time": "计划最早开始日期", "act_start_time": "实际开始日期",
        "act_end_time": "实际结束日期", "trans_time": "事件发生日期", "qcdate": "检验日期",
        "rec_time": "记录日期", "in_time": "进入日期", "out_time": "离开日期",
    }
    for table in payload.get("tables") or []:
        rows = table["rows"]
        lines.append(f"\n### {table['label']}：{rows:,} 条活动记录")
        daily = table.get("daily_rows") or {}
        if daily:
            lines.append("按日留痕：" + "；".join(f"{day[5:]} {count:,}条" for day, count in sorted(daily.items())))
        lines.append("未列日期表示本次未匹配到记录，不代表停产或工作未开展。")
        dates = table.get("time_fields") or {}
        if dates:
            lines.append("统计日期依据：" + "、".join(time_names.get(name, "业务日期") for name in dates) + "。按登记或开始日期入选不等于本周已完工。")
        numeric = table.get("numeric_quality") or {}
        if "num" in numeric:
            valid = numeric["num"].get("valid", 0)
            lines.append("产品数量依据：本次未取得可汇总的数量。" if not valid else "产品数量依据：存在数量数值，但计量单位尚未核实，不能换算为产量。")
        name = table["table"]
        if name == "tblwipqcitemdetail_zqrail" and rows:
            missing = table.get("groups", {}).get("qcresult", {}).get("未填写", 0)
            lines.append("检验判断：本次未取得明确检验结论，暂不能判断产品是否可放行；应核对批次检验凭据。" if missing == rows else "检验判断：提供了部分结论原值，但未取得经业务确认的判定说明，本摘要不计算合格率。")
        elif name in {"meas_stat_rec", "measuring_tools_data"}:
            lines.append("量具判断：活动留痕不能直接证明量具全部可用或测量合格，需核对相应检验与使用记录。")
        elif name in {"iot_evt", "iot_evt_prod"}:
            lines.append("运行判断：事件条数不等于设备数、产量、故障数或在线率。每天有事件也不能证明所有终端持续在线。")
        elif name == "oee_loss":
            lines.append("损失判断：本次未取得足够的有效工时、受影响数量和合格结论，不计算设备综合效率。应核对损失对应设备、时段和影响。")
        samples = list(dict.fromkeys(str(row["name_zh"]) for row in table.get("samples", []) if row.get("name_zh")))
        if samples:
            lines.append("活动样例（仅为所取样例，不代表全部或排名）：" + "、".join(samples))
    if not payload.get("tables"):
        lines.append("本次范围内未匹配到业务活动记录，不能据此推断生产停顿。")
    if "daily_report_comparison" in payload:
        lines.append("\n### 日报与 MES 对照")
        lines.append("按日报明确写出的工单或批次编号在所选周精确匹配；相关记录需核对业务日期与内容，不能据此确认个人产量或完成情况。")
        if not payload["daily_report_comparison"]:
            lines.append("日报未提供可用于对照的工单或批次编号，只能按业务日期和事项做趋势对照。")
        for item in payload["daily_report_comparison"]:
            kind = "批次" if item["kind"] == "lot" else "工单"
            sources = "、".join(f"{entry['author']} {entry['date']}" for entry in item["sources"])
            matches = "；".join(f"{match['date']} {match['activity']} {match['rows']}条" for match in item["matches"])
            lines.append(f"- {kind} {item['identifier']}（日报：{sources}）：{matches or '同周未匹配到 MES 记录，需人工核对'}")
    lines.append("业务状态尚未取得经确认的解释，本摘要不据此判定已完工、停机、合格或任务积压。缺少的信息不能推断为整个系统不存在相关功能。")
    lines.append("本次仅按所选周读取候选记录，没有对全部历史资料做日期质量检查。" if direct else "全历史检查结果不能当作本周异常。")
    return "\n".join(lines)
