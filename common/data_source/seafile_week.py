"""Deterministic ISO-week resolution and path helpers for Seafile weekly reports."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Optional
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)


def normalise_path(path: Optional[str]) -> str:
    if not path:
        return "/"
    path = path.strip()
    if not path.startswith("/"):
        path = f"/{path}"
    return path.rstrip("/") or "/"


def parse_mtime(raw_mtime) -> datetime:
    if not raw_mtime:
        return datetime.now(timezone.utc)
    if isinstance(raw_mtime, (int, float)):
        return datetime.fromtimestamp(raw_mtime, tz=timezone.utc)
    if isinstance(raw_mtime, str):
        try:
            return datetime.fromtimestamp(int(raw_mtime), tz=timezone.utc)
        except ValueError:
            pass
        try:
            return datetime.fromisoformat(raw_mtime)
        except ValueError:
            pass
    logger.warning("Unparseable mtime %r, using current time", raw_mtime)
    return datetime.now(timezone.utc)


def host_of(url: str) -> str:
    return (urlparse(url).hostname or "").lower()


def running_in_docker() -> bool:
    return Path("/.dockerenv").exists()


def rewrite_seafile_url_for_runtime(seafile_url: str) -> tuple[str, list[str]]:
    """Rewrite Docker-only hostnames when RAGFlow is running on the host.

    Data-source configs often store ``http://host.docker.internal:8082`` so a
    container can reach Seafile on the host. The host Python process must use
    127.0.0.1 instead — ``host.docker.internal`` resolves to a LAN address
    that commonly returns 502.
    """
    raw = (seafile_url or "").rstrip("/")
    parsed = urlparse(raw)
    hosts: list[str] = []
    hostname = (parsed.hostname or "").lower()
    if hostname:
        hosts.append(hostname)
    if hostname == "host.docker.internal" and not running_in_docker():
        port = parsed.port
        new_host = f"127.0.0.1:{port}" if port else "127.0.0.1"
        rewritten = parsed._replace(netloc=new_host).geturl().rstrip("/")
        hosts.extend(["127.0.0.1", "localhost"])
        logger.info("Rewrote Seafile URL %s -> %s for host runtime", raw, rewritten)
        return rewritten, hosts
    return raw, hosts


def path_in_scope(path: str, sync_path: str) -> bool:
    path = normalise_path(path)
    sync_path = normalise_path(sync_path)
    if any(part in {".", ".."} for part in path.split("/")):
        return False
    if sync_path == "/":
        return True
    return path == sync_path or path.startswith(sync_path.rstrip("/") + "/")

WEEK_ID_RE = re.compile(r"(\d{4})-W(\d{2})")
DATE_RE = re.compile(r"(\d{4})-(\d{2})-(\d{2})")
FLEX_DATE_RE = re.compile(r"(\d{4})[-./](\d{1,2})[-./](\d{1,2})")
LAST_WEEK_RE = re.compile(r"上(?:一|个)?(?:完整)?周|\blast week\b", re.IGNORECASE)
THIS_WEEK_RE = re.compile(r"本周|这(?:一)?周|\bthis week\b", re.IGNORECASE)


@dataclass(frozen=True)
class WeekWindow:
    week_id: str
    start: datetime
    end: datetime
    previous_week_id: str
    timezone: str


def iso_week_id(value: date) -> str:
    iso = value.isocalendar()
    return f"{iso.year}-W{iso.week:02d}"


def week_bounds(week_id: str, tz: ZoneInfo) -> tuple[datetime, datetime]:
    match = WEEK_ID_RE.fullmatch(week_id)
    if not match:
        raise ValueError(f"invalid week_id {week_id!r}")
    year = int(match.group(1))
    week = int(match.group(2))
    monday = date.fromisocalendar(year, week, 1)
    sunday = monday + timedelta(days=6)
    start = datetime(monday.year, monday.month, monday.day, tzinfo=tz)
    end = datetime(sunday.year, sunday.month, sunday.day, 23, 59, 59, 999999, tzinfo=tz)
    return start, end


def previous_iso_week_id(week_id: str) -> str:
    match = WEEK_ID_RE.fullmatch(week_id)
    if not match:
        raise ValueError(f"invalid week_id {week_id!r}")
    year = int(match.group(1))
    week = int(match.group(2))
    monday = date.fromisocalendar(year, week, 1) - timedelta(days=7)
    return iso_week_id(monday)


def parse_week_from_query(query: str) -> str | None:
    if not query:
        return None
    week_match = WEEK_ID_RE.search(query)
    if week_match:
        return f"{week_match.group(1)}-W{week_match.group(2)}"
    date_match = DATE_RE.search(query)
    if date_match:
        day = date(int(date_match.group(1)), int(date_match.group(2)), int(date_match.group(3)))
        return iso_week_id(day)
    return None


def resolve_week(
    now: datetime | None = None,
    timezone_name: str = "Asia/Shanghai",
    week_mode: str = "this_week",
    query: str = "",
) -> WeekWindow:
    try:
        tz = ZoneInfo(timezone_name or "Asia/Shanghai")
    except Exception:
        tz = ZoneInfo("Asia/Shanghai")
        timezone_name = "Asia/Shanghai"

    if now is None:
        now = datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    local_now = now.astimezone(tz)
    local_today = local_now.date()

    week_id = parse_week_from_query(query or "")
    mode = (week_mode or "this_week").strip()
    if not week_id:
        last_week = LAST_WEEK_RE.search(query) or (not THIS_WEEK_RE.search(query) and mode == "last_complete_week")
        if last_week:
            last_sunday = local_today - timedelta(days=local_today.isoweekday())
            week_id = iso_week_id(last_sunday)
        else:
            week_id = iso_week_id(local_today)

    start, end = week_bounds(week_id, tz)
    if start > local_now:
        raise ValueError("报告周尚未开始。")
    end = min(end, local_now)
    return WeekWindow(
        week_id=week_id,
        start=start,
        end=end,
        previous_week_id=previous_iso_week_id(week_id),
        timezone=timezone_name,
    )


def completed_daily_window(data: object) -> WeekWindow:
    if (
        not isinstance(data, dict)
        or data.get("coverage_status") != "complete"
        or not data.get("expected_count")
        or not data.get("daily_entries")
        or data.get("missing_reports")
        or data.get("unreadable_reports")
    ):
        raise ValueError("日报尚未通过逐人逐日覆盖检查。")
    week_id = data["week_id"]
    timezone_name = data["timezone"]
    zone = ZoneInfo(timezone_name)
    first, last = week_bounds(week_id, zone)
    start, end = (datetime.fromisoformat(data[key]) for key in ("start", "end"))
    if start.tzinfo is None or end.tzinfo is None or start != first or not first <= end <= last:
        raise ValueError("日报统计窗口无效。")
    return WeekWindow(week_id, first, end.astimezone(zone), previous_iso_week_id(week_id), timezone_name)


WEEKLY_OUTPUT_FORMATS = ("md", "docx", "pdf")
_OUTPUT_FORMAT_ALIASES = {
    "md": "md",
    "markdown": "md",
    "docx": "docx",
    "doc": "docx",
    "pdf": "pdf",
}
_CONTENT_TYPES = {
    "md": "text/markdown",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "pdf": "application/pdf",
}


def normalize_weekly_output_format(value: str | None) -> str:
    key = (value or "md").strip().lower()
    if key.startswith("."):
        key = key[1:]
    mapped = _OUTPUT_FORMAT_ALIASES.get(key)
    if not mapped:
        raise ValueError(f"output_format must be one of {', '.join(WEEKLY_OUTPUT_FORMATS)}, got {value!r}")
    return mapped


def weekly_report_content_type(output_format: str | None = "md") -> str:
    return _CONTENT_TYPES[normalize_weekly_output_format(output_format)]


def weekly_report_filename(week_id: str, output_format: str | None = "md") -> str:
    if not WEEK_ID_RE.fullmatch(week_id or ""):
        raise ValueError(f"week_id must look like YYYY-Www, got {week_id!r}")
    fmt = normalize_weekly_output_format(output_format)
    return f"weekly-report-{week_id}.{fmt}"


def seafile_publish_configured(repo_id: str | None, path: str | None) -> bool:
    """WeeklyPublish writes to Seafile only when both library and path are set."""
    return bool(str(repo_id or "").strip()) and bool(str(path or "").strip())


def resolve_library_id(libraries: list[dict], repo: str) -> str:
    wanted = (repo or "").strip()
    if not wanted:
        raise ValueError("Seafile 资料库不能为空。")
    for lib in libraries or []:
        if (lib.get("id") or "").strip() == wanted:
            return wanted
    for lib in libraries or []:
        if (lib.get("name") or "").strip() == wanted and lib.get("id"):
            return str(lib["id"])
    raise ValueError(f"找不到 Seafile 资料库 {wanted!r}。")


def parse_report_date(value: str | None) -> date | None:
    if not value:
        return None
    match = FLEX_DATE_RE.search(str(value))
    if not match:
        return None
    try:
        return date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
    except ValueError:
        return None


def file_in_week(window: WeekWindow, report_date: str = "", mtime=None) -> bool:
    """Prefer the date encoded in the filename, then fall back to mtime."""
    parsed = parse_report_date(report_date)
    if parsed is not None:
        return window.start.date() <= parsed <= window.end.date()
    modified = parse_mtime(mtime)
    if modified.tzinfo is None:
        modified = modified.replace(tzinfo=timezone.utc)
    start = window.start if window.start.tzinfo else window.start.replace(tzinfo=timezone.utc)
    end = window.end if window.end.tzinfo else window.end.replace(tzinfo=timezone.utc)
    return start <= modified <= end


def search_roots_for_libraries(libraries: list[dict], requested_path: str) -> list[tuple[str, str]]:
    """Map a path onto libraries.

    If the path is a single segment that matches a library name (e.g. ``/日报``
    when a library is named 日报), search that library from ``/``. Otherwise
    search each library from the requested path.
    """
    path = normalise_path(requested_path)
    name = path.strip("/")
    roots: list[tuple[str, str]] = []
    named: list[tuple[str, str]] = []
    for lib in libraries or []:
        lib_id = (lib.get("id") or "").strip()
        if not lib_id:
            continue
        lib_name = (lib.get("name") or "").strip()
        if name and lib_name == name:
            named.append((lib_id, "/"))
        else:
            roots.append((lib_id, path))
    return named or roots


def seafile_library_rows(libraries: list[dict] | None) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    seen: set[str] = set()
    for lib in libraries or []:
        lib_id = str(lib.get("id") or lib.get("repo_id") or "").strip()
        if not lib_id or lib_id in seen:
            continue
        seen.add(lib_id)
        name = str(lib.get("name") or lib.get("repo_name") or lib_id).strip() or lib_id
        rows.append({"id": lib_id, "name": name})
    rows.sort(key=lambda item: item["name"].lower())
    return rows


def seafile_directory_rows(path: str, entries: list[dict] | None) -> list[dict[str, str]]:
    base = normalise_path(path)
    rows: list[dict[str, str]] = []
    for item in entries or []:
        name = str(item.get("name") or "").strip()
        if not name or name in {".", ".."}:
            continue
        kind = str(item.get("type") or "file")
        rows.append({"name": name, "path": normalise_path(f"{base}/{name}"), "type": kind})
    rows.sort(key=lambda item: (item["type"] != "dir", item["name"].lower()))
    return rows


def merge_seafile_browse_config(stored: dict | None, supplied: dict | None) -> dict:
    """Overlay a form config onto a saved connector without dropping a blank token."""
    if supplied is not None and not isinstance(supplied, dict):
        raise ValueError("config must be an object")
    base = dict(stored or {})
    incoming = supplied or {}
    url = str(incoming.get("seafile_url") or "").strip()
    if url:
        base["seafile_url"] = url
    if "include_shared" in incoming:
        base["include_shared"] = incoming.get("include_shared")
    incoming_credentials = incoming.get("credentials") or {}
    if incoming_credentials and not isinstance(incoming_credentials, dict):
        raise ValueError("credentials must be an object")
    credentials = dict(base.get("credentials") or {})
    for key in ("seafile_token", "repo_token"):
        value = str((incoming_credentials or {}).get(key) or "").strip()
        if value:
            credentials[key] = value
    base["credentials"] = credentials
    return base


def browse_seafile_with_client(client, repo_id: str = "", path: str = "/") -> dict:
    """List libraries, or one directory inside a library.

    An account token lists every visible library. A repo token that is the only
    credential can only see its own library.
    """
    repo_id = (repo_id or "").strip()
    if not repo_id:
        if getattr(client, "use_repo_token", False) and not getattr(client, "token", None):
            info = client.get_repo_info() or {}
            libraries = seafile_library_rows([info])
        else:
            libraries = seafile_library_rows(client.list_libraries())
        return {"libraries": libraries, "entries": []}
    entries = seafile_directory_rows(path, client.list_dir(repo_id, normalise_path(path)))
    return {"libraries": [], "entries": entries}
