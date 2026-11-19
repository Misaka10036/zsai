from types import SimpleNamespace

from agent.tools.seafile import Seafile, SeafileParam
from common.data_source.seafile_week import resolve_week


def test_coverage_requires_a_readable_report_for_each_person_and_day():
    tool = Seafile.__new__(Seafile)
    tool._param = SeafileParam()
    tool._param.path = "/reports"
    tool._param.require_complete = True
    tool._param.expected_authors = ["甲", "乙"]
    tool._param.expected_weekdays = [1, 2]
    tool._canvas = SimpleNamespace(get_variable_value=lambda _: "2026-W44")
    scope = {"sync_scope": "directory", "repo_id": "daily", "sync_path": "/reports"}
    files = ["甲-2026-10-26.md", "甲-2026-10-27.md", "乙-2026-10-26.md", "乙-2026-10-27.pdf"]

    class Client:
        def list_dir(self, _, path):
            assert path == "/reports"
            return [{"type": "file", "name": name, "size": 10} for name in files]

        def get_download_link(self, _, path):
            return None if path.endswith("甲-2026-10-27.md") else path

        def download(self, _):
            return b"A daily report"

    data = tool._search(Client(), scope, {})
    assert data["coverage_status"] == "blocked"
    assert data["expected_count"] == 4
    assert data["received_count"] == 2
    assert data["missing_reports"] == [{"author": "乙", "date": "2026-10-27"}, {"author": "甲", "date": "2026-10-27"}]
    assert data["unreadable_reports"] == [{"path": "/reports/甲-2026-10-27.md", "reason": "no_download_link"}]
    assert {entry["date"] for entry in data["daily_entries"]} == {"2026-10-26"}


def test_empty_directory_never_searches_the_library_root():
    tool = Seafile.__new__(Seafile)
    tool._param = SeafileParam()
    tool._param.path = "/reports"
    tool._param.expected_authors = ["甲"]
    tool._param.require_complete = True
    tool._canvas = SimpleNamespace(get_variable_value=lambda _: "2026-W44")
    scope = {"sync_scope": "directory", "repo_id": "daily", "sync_path": "/reports"}

    class Client:
        def list_dir(self, _, path):
            assert path == "/reports"
            return []

    assert tool._search(Client(), scope, {})["coverage_status"] == "blocked"


def test_excluded_daily_report_subtree_is_never_opened():
    tool = Seafile.__new__(Seafile)
    tool._param = SeafileParam()
    tool._param.exclude_paths = ["/周报直连验收"]
    visited = []

    class Client:
        def list_dir(self, _, path):
            visited.append(path)
            if path == "/":
                return [{"type": "dir", "name": "周报直连验收"}, {"type": "dir", "name": "周报直连验收归档"}]
            return [{"type": "file", "name": "甲-2026-10-26.md"}]

    files = tool._walk_files(Client(), "daily", "/", resolve_week(query="2026-W44"))
    assert visited == ["/", "/周报直连验收归档"]
    assert [item["path"] for item in files] == ["/周报直连验收归档/甲-2026-10-26.md"]
