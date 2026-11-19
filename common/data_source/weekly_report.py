"""Render Agent-authored weekly reports and charts from their structured source facts."""
from __future__ import annotations

import base64
import math
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from io import BytesIO
from pathlib import Path
from xml.sax.saxutils import escape

import markdown
from bs4 import BeautifulSoup, NavigableString
from PIL import Image as PILImage
from PIL import ImageDraw, ImageFont

from common.data_source.seafile_week import normalize_weekly_output_format


def _font(size):
    paths = (
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
        "C:/Windows/Fonts/simhei.ttf",
        "C:/Windows/Fonts/msyh.ttc",
    )
    for path in paths:
        if Path(path).is_file():
            return ImageFont.truetype(path, size)
    raise RuntimeError("Weekly report charts require a CJK font such as Noto Sans CJK.")


@dataclass
class _Chart:
    section: str
    title: str
    caption: str
    image: bytes


def _daily_chart(title, panels, days):
    image = PILImage.new("RGB", (1600, 720), "#F4F7FB")
    draw = ImageDraw.Draw(image)
    normal, small, heading = _font(30), _font(25), _font(40)
    draw.text((35, 22), title, font=heading, fill="#172E48")
    panel_width = 1530 / len(panels)
    for index, (label, values, color) in enumerate(panels):
        x = 35 + index * panel_width
        draw.text((x + 15, 100), label, font=normal, fill="#172E48")
        draw.text((x + 15, 145), "单位：条", font=small, fill="#61738A")
        maximum = max(values.values(), default=0)
        step = max(1, 10 ** math.floor(math.log10(max(1, maximum / 4))))
        ceiling = max(4, math.ceil(maximum / (4 * step)) * 4 * step)
        left, right, top, bottom = x + 100, x + panel_width - 40, 225, 555
        for tick in range(5):
            y = bottom - (bottom - top) * tick / 4
            draw.line((left, y, right, y), fill="#DCE3E9", width=2)
            draw.text((x + 3, y - 15), f"{ceiling * tick / 4:,.0f}", font=small, fill="#61738A")
        spacing = (right - left) / max(1, len(days))
        for i, day in enumerate(days):
            # An absent day is not automatically evidence of zero activity.
            value = values.get(day)
            center = left + spacing * (i + .5)
            label = day[5:].replace("-", "/")
            draw.text((center, bottom + 24), label, anchor="mt", font=small, fill="#61738A")
            if value is None:
                draw.text((center, bottom - 30), "--", anchor="mt", font=small, fill="#61738A")
                continue
            y = bottom - (bottom - top) * value / ceiling
            if value:
                draw.rounded_rectangle((center - spacing * .3, y, center + spacing * .3, bottom), radius=4, fill=color)
            draw.text((center, y - 38), f"{value:,}", anchor="mt", font=small, fill="#172E48")
    draw.text((35, 655), "各图独立刻度；-- 表示未匹配到记录，不代表停产。", font=small, fill="#61738A")
    output = BytesIO()
    image.save(output, "PNG")
    return output.getvalue()


def _charts(data):
    tables = {table["table"]: table for table in data.get("tables", [])}
    if not tables or not data.get("start") or not data.get("end"):
        return []
    start, end = date.fromisoformat(data["start"][:10]), date.fromisoformat(data["end"][:10])
    days = [(start + timedelta(days=i)).isoformat() for i in range((end - start).days + 1)]
    charts = []
    for section, title, specs, caption in (
        ("生产", "生产安排与工序活动节奏", (("seg_req", "工序安排记录", "#426BA6"), ("seg_rep", "工序执行记录", "#168878")), "按各自业务日期观察活动节奏；两类记录不作完成率比较，也不代表完工件数。"),
        ("质量", "检验与测量活动", (("tblwipqcitemdetail_zqrail", "检验记录", "#426BA6"), ("measuring_tools_data", "量具测量记录", "#168878")), "按各自业务日期统计活动；记录量反映活动留痕，不能据此判断合格率或产品放行。"),
        ("设备", "运行采集活动", (("iot_evt", "物联网事件", "#426BA6"), ("iot_evt_prod", "产品围栏事件", "#168878")), "按各自业务日期统计采集活动；事件数不等于设备数、在线率或物流周转效率。"),
    ):
        panels = [(label, tables[name]["daily_rows"], color) for name, label, color in specs if tables.get(name, {}).get("daily_rows")]
        if panels:
            charts.append(_Chart(section, title, caption, _daily_chart(title, panels, days)))
    return charts


def _inline(node):
    if isinstance(node, NavigableString):
        return escape(str(node))
    body = "".join(_inline(child) for child in node.children)
    if node.name in {"strong", "b"}:
        return f"<b>{body}</b>"
    if node.name in {"em", "i"}:
        return f"<i>{body}</i>"
    if node.name == "br":
        return "<br/>"
    return body


def _image(source):
    if not source.startswith("data:image/") or ";base64," not in source:
        return None
    encoded = source.split(";base64,", 1)[1]
    if len(encoded) > 14_000_000:
        raise ValueError("Report image exceeds 10 MB.")
    raw = base64.b64decode(encoded, validate=True)
    with PILImage.open(BytesIO(raw)) as image:
        image.verify()
    return raw


def _appendix(data):
    direct = data.get("source", {}).get("type") == "postgresql"
    if direct:
        source = data["source"]
        return [
            "图表阅读说明",
            f"统计日期：{data.get('start', '')[:10]} 至 {data.get('end', '')[:10]}。",
            f"生产资料：PostgreSQL 按周查询；读取时点：{source.get('read_at', '')}。不代表持续实时监控。",
            "图中数量为相应业务的记录条数，不是产品件数；不同业务之间不相加或计算完成率。缺少记录不表示停产。",
        ]
    return [
        "图表阅读说明",
        f"统计日期：{data.get('start', '')[:10]} 至 {data.get('end', '')[:10]}。历史统计不代表当前生产状态。",
        f"历史资料：{data.get('snapshot', {}).get('name', '本次输入的MES统计')}。仅分析本次取得的业务范围。",
        "图中数量均为相应业务的记录条数，不是产品件数；不同业务之间不相加或计算完成率。缺少结论不表示不合格，缺少记录不表示停产。",
    ]


def _report_blocks(soup, charts):
    """Place each chart next to its business analysis, before the next section."""
    pending = list(charts)
    active = []
    for node in soup.children:
        if getattr(node, "name", None) in {"h1", "h2"}:
            yield from active
            active = []
            heading = node.get_text()
            active = [chart for chart in pending if node.name == "h2" and chart.section in heading]
            pending = [chart for chart in pending if chart not in active]
        yield node
    yield from active
    yield from pending


def _pdf(soup, data, charts):
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.platypus import Image, KeepTogether, PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    font = "WeeklyCJK"
    if Path("C:/Windows/Fonts/simsun.ttc").is_file():
        pdfmetrics.registerFont(TTFont(font, "C:/Windows/Fonts/simsun.ttc", subfontIndex=0))
    else:
        font = "STSong-Light"
        pdfmetrics.registerFont(UnicodeCIDFont(font))
    # The CJK body font also handles Markdown emphasis without a Latin fallback.
    pdfmetrics.registerFontFamily(font, normal=font, bold=font, italic=font, boldItalic=font)
    body = ParagraphStyle("body", fontName=font, fontSize=11, leading=20, wordWrap="CJK", spaceAfter=11, textColor=colors.HexColor("#253C53"))
    note = ParagraphStyle("note", parent=body, fontSize=9, leading=15, textColor=colors.HexColor("#61738A"))
    headings = {f"h{level}": ParagraphStyle(f"h{level}", parent=body, fontSize=24 if level == 1 else 17 if level == 2 else 12, leading=34 if level == 1 else 26, spaceBefore=12, spaceAfter=12, keepWithNext=True, textColor=colors.HexColor("#172E48")) for level in range(1, 7)}
    story = []
    width = A4[0] - 88
    section_count = 0
    def paragraph(text, style=body):
        return Paragraph(text or " ", style)
    def add(node):
        nonlocal section_count
        if isinstance(node, NavigableString):
            if str(node).strip(): story.append(paragraph(escape(str(node))))
        elif node.name in headings:
            if node.name == "h2":
                if charts and section_count:
                    story.append(PageBreak())
                section_count += 1
            story.append(paragraph(_inline(node), headings[node.name]))
        elif node.name == "table":
            rows = [[paragraph(_inline(cell)) for cell in row.find_all(["td", "th"], recursive=False)] for row in node.find_all("tr")]
            if not rows: return
            columns = max(map(len, rows))
            rows = [row + [""] * (columns - len(row)) for row in rows]
            item = Table(rows, colWidths=[width / columns] * columns, repeatRows=1, hAlign="LEFT", splitInRow=1)
            item.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#DCE7F1")), ("GRID", (0, 0), (-1, -1), .4, colors.HexColor("#D9D9D9")), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("TOPPADDING", (0, 0), (-1, -1), 6), ("BOTTOMPADDING", (0, 0), (-1, -1), 6), ("LEFTPADDING", (0, 0), (-1, -1), 7), ("RIGHTPADDING", (0, 0), (-1, -1), 7)]))
            item.spaceAfter = 11
            story.append(item)
        elif node.name in {"ul", "ol"}:
            for index, item in enumerate(node.find_all("li", recursive=False), 1):
                story.append(paragraph((f"{index}. " if node.name == "ol" else "• ") + _inline(item)))
        elif node.name == "img":
            raw = _image(node.get("src", ""))
            if raw:
                with PILImage.open(BytesIO(raw)) as image: ratio = image.height / image.width
                story.append(Image(BytesIO(raw), width=width, height=min(width * ratio, 320)))
            else:
                story.append(paragraph("图片未附加：" + escape(node.get("alt", ""))))
        elif node.name == "p" and node.find("img"):
            for child in node.children: add(child)
        elif node.name in {"p", "blockquote", "pre"}:
            style = body
            if node.name == "blockquote":
                style = ParagraphStyle("callout", parent=body, backColor=colors.HexColor("#EBF3F8"), borderPadding=12, spaceBefore=8, spaceAfter=18)
            story.append(paragraph(_inline(node).replace("\n", "<br/>"), style))
        elif node.name not in {"script", "style", "hr"}:
            for child in node.children: add(child)
    for block in _report_blocks(soup, charts):
        if isinstance(block, _Chart):
            story.append(KeepTogether([Image(BytesIO(block.image), width=width, height=width * 720 / 1600), Spacer(1, 8), paragraph(escape(block.caption), note)]))
        else:
            add(block)
    if data:
        story += [Spacer(1, 8), paragraph("图表阅读说明", headings["h3"])]
        story += [paragraph(escape(line), note) for line in _appendix(data)[1:]]
    output = BytesIO()
    def footer(canvas, doc):
        canvas.setStrokeColor(colors.HexColor("#DCE5EE"))
        canvas.line(44, 38, A4[0] - 44, 38)
        canvas.setFont(font, 8)
        canvas.setFillColor(colors.HexColor("#61738A"))
        canvas.drawString(44, 25, f"生产经营周报  {data.get('week_id', '')}")
        canvas.drawRightString(A4[0] - 44, 25, str(doc.page))
    SimpleDocTemplate(output, pagesize=A4, leftMargin=44, rightMargin=44, topMargin=40, bottomMargin=43, pageCompression=1).build(story, onFirstPage=footer, onLaterPages=footer)
    return output.getvalue()


def _docx(soup, data, charts):
    from docx import Document
    from docx.oxml.ns import qn
    from docx.shared import Inches, Pt, RGBColor

    document = Document()
    for name in ("Normal", "Title", "Heading 1", "Heading 2", "Heading 3"):
        style = document.styles[name]
        style.font.name = "SimSun"
        style.font.color.rgb = RGBColor(0, 0, 0)
        style.element.get_or_add_rPr().get_or_add_rFonts().set(qn("w:eastAsia"), "SimSun")
    document.styles["Normal"].font.size = Pt(10)
    def add(node):
        if isinstance(node, NavigableString): return
        if node.name in {"h1", "h2", "h3", "h4", "h5", "h6"}:
            document.add_heading(node.get_text(), level=min(3, int(node.name[1])))
        elif node.name == "table":
            rows = [[cell.get_text(" ", strip=True) for cell in row.find_all(["td", "th"], recursive=False)] for row in node.find_all("tr")]
            if not rows: return
            item = document.add_table(rows=0, cols=max(map(len, rows)))
            item.style = "Table Grid"
            for row in rows:
                for cell, text in zip(item.add_row().cells, row): cell.text = text
        elif node.name in {"ul", "ol"}:
            for item in node.find_all("li", recursive=False): document.add_paragraph(item.get_text(), style="List Number" if node.name == "ol" else "List Bullet")
        elif node.name == "img":
            raw = _image(node.get("src", ""))
            if raw: document.add_picture(BytesIO(raw), width=Inches(6.2))
        elif node.name == "p" and node.find("img"):
            for child in node.children: add(child)
        elif node.name in {"p", "pre", "blockquote"}:
            document.add_paragraph(node.get_text())
        elif node.name not in {"script", "style", "hr"}:
            for child in node.children: add(child)
    for block in _report_blocks(soup, charts):
        if isinstance(block, _Chart):
            document.add_picture(BytesIO(block.image), width=Inches(6.2))
            document.add_paragraph(block.caption)
        else:
            add(block)
    if data:
        for line in _appendix(data): document.add_paragraph(line)
    output = BytesIO(); document.save(output)
    return output.getvalue()


def weekly_report_evidence(daily: dict, production: dict, *, simulated: bool) -> tuple[str, str]:
    """Build the factual part of the report from validated, same-window inputs."""
    entries = daily["daily_entries"]
    comparisons = production["daily_report_comparison"]
    simulated_entries = {
        (entry["author"], entry["date"])
        for entry in entries
        if entry["author"].startswith("模拟") or all("模拟日报" in item["content"] for item in entry["files"])
    }
    if not simulated:
        comparisons = [
            item for item in comparisons
            if any((source["author"], source["date"]) not in simulated_entries for source in item["sources"])
        ]
    by_person_date = defaultdict(list)
    for comparison in comparisons:
        for key in {(source["author"], source["date"]) for source in comparison["sources"]}:
            by_person_date[key].append(comparison)
    weeks = production["start"][:10], production["end"][:10]
    tables = {row["table"]: row for row in production["tables"]}
    title = f"# {daily['week_id']} 生产经营周报"
    if simulated:
        title += "（模拟日报与模拟 MES 验收）"
    lines = [title, "", f"统计日期 {weeks[0]} 至 {weeks[1]}。"]
    if simulated:
        lines.extend(["", "两份数据源均为模拟验收资料，结论仅适用于本次模拟。"])
    elif simulated_entries:
        lines.extend(["", "人员日报含模拟项，相关行仅标注资料性质。"])
    matched = sum(bool(item["matches"]) for item in comparisons)
    people = len({entry["author"] for entry in entries})
    days = len({entry["date"] for entry in entries})
    lines.extend([
        "", "## 一、本周结论", "",
        f"- 收到 {daily['received_count']} 份可读日报，覆盖 {people} 人、{days} 个日期，共 {len(entries)} 个人员日期组合。",
        f"- {len(comparisons)} 个日报工单或批次编号中，{matched} 个在同周 MES 有记录。"
        if comparisons else "- 日报缺少明确编号，本次按日期和事项对照。",
        "- 匹配到的记录可作为核对线索，个人产量、工序完成和产品放行仍需业务凭据。",
        "", "### 人员日报汇总", "",
        "| 人员 | 日期 | 进展或阻塞（日报摘录） | MES 对照 |",
        "| --- | --- | --- | --- |",
    ])
    for entry in entries:
        key = entry["author"], entry["date"]
        if not simulated and key in simulated_entries:
            lines.append(f"| {entry['author']} | {entry['date']} | 模拟日报，仅供流程核对 | 未计入实际业务对照 |")
            continue
        excerpts = []
        for item in entry["files"]:
            text = " ".join(line.strip() for line in item["content"].splitlines() if line.strip() and not line.lstrip().startswith("#"))
            text = text or " ".join(item["content"].split())
            excerpts.append(text[:180] + ("…" if len(text) > 180 else ""))
        facts = []
        for item in by_person_date[key]:
            same_day = [match for match in item["matches"] if match["date"] == entry["date"]]
            kind = "批次" if item["kind"] == "lot" else "工单"
            match_text = "、".join(f"{fact['activity'].replace('实绩', '执行')} {fact['rows']} 条" for fact in same_day)
            if not same_day:
                other_days = sorted({match["date"] for match in item["matches"]})
                match_text = "同周其他日期有记录（" + "、".join(other_days) + "）" if other_days else "同周未匹配"
            facts.append(f"{kind} {item['identifier'].upper()}（{match_text}）")
        author = entry["author"].replace("|", "&#124;")
        body = "；".join(excerpts).replace("|", "&#124;")
        comparison = "；".join(facts) or "未取得可核对的工单或批次编号。"
        lines.append(f"| {author} | {entry['date']} | {body} | {comparison} |")

    for heading, names, note in (
        ("二、生产安排与执行", {"prod_req": "任务计划", "seg_req": "工序安排", "seg_rep": "工序执行"},
         "计划和执行采用各自的业务日期；条数用于核查登记节奏，不能换算为产量或达成率。"),
        ("三、质量与放行", {"tblwipqcitemdetail_zqrail": "检验活动", "measuring_tools_data": "量具测量"},
         "暂不能判断是否可放行。应核对批次检验凭据，活动记录不能代替合格结论。"),
        ("四、设备与运行保障", {"iot_evt": "物联网事件", "iot_evt_prod": "产品围栏事件", "oee_loss": "设备损失登记"},
         "事件数量用于定位需复核的日期，不能直接判断设备是否在线、停机或发生故障。"),
    ):
        lines.extend(["", f"## {heading}", ""])
        for table, name in names.items():
            if table in tables:
                row = tables[table]
                detail = "，".join(f"{day[5:]} {count} 条" for day, count in row["daily_rows"].items())
                lines.append(f"- {name} {row['rows']} 条。{detail}。")
        lines.extend(["", note])
    source = production.get("source", {})
    source_note = (
        f"PostgreSQL 按周只读查询，读取时点 {source['read_at']}。" if source.get("type") == "postgresql"
        else "生产数据来自所选 Seafile 历史镜像。"
    )
    notes = (
        f"### 资料说明\n\n人员进展来自 Seafile 日报。{source_note}"
        "本次使用同周资料核对编号及业务日期，无同口径的上周统计用于计算环比。"
    )
    return "\n".join(lines), notes


def render_weekly_report(content: str, output_format: str | None = "md", production_data: dict | None = None) -> bytes:
    """Render generated Markdown without Pandoc or untrusted external image fetches."""
    fmt = normalize_weekly_output_format(output_format)
    text = "" if content is None else str(content)
    if fmt == "md":
        return text.encode("utf-8")
    data = production_data or {}
    soup = BeautifulSoup(markdown.markdown(text, extensions=["tables", "fenced_code"]), "html.parser")
    charts = _charts(data)
    return _docx(soup, data, charts) if fmt == "docx" else _pdf(soup, data, charts)
