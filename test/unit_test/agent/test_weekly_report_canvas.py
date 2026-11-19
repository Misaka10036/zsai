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
import json
import re
from pathlib import Path

from jinja2.sandbox import SandboxedEnvironment

ROOT = Path(__file__).resolve().parents[3]


def test_canvas_forms_expose_daily_location_and_weekly_output():
    seafile_form = (ROOT / "web/src/pages/agent/form/seafile-form/index.tsx").read_text(encoding="utf-8")
    production_form = (ROOT / "web/src/pages/agent/form/production-data-form/index.tsx").read_text(encoding="utf-8")
    write_form = (ROOT / "web/src/pages/agent/form/dataset-write-form/index.tsx").read_text(encoding="utf-8")
    en = (ROOT / "web/src/locales/en.ts").read_text(encoding="utf-8")
    zh = (ROOT / "web/src/locales/zh.ts").read_text(encoding="utf-8")

    assert 'name="path"' in seafile_form
    assert 'name="filename_regex"' in production_form
    assert "productionDataConnector" in production_form
    assert "flow.seafilePath" in seafile_form
    assert 'name="output_format"' in write_form
    assert 'name="seafile_repo_id"' in write_form
    assert 'name="seafile_path"' in write_form
    assert "datasetWriteOutputFormat" in en
    assert "datasetWriteOutputFormat" in zh
    assert "seafilePath: 'Daily-report folder'" in en
    assert "seafilePath: '日报目录'" in zh


def test_weekly_report_template_has_location_and_format():
    template = json.loads((ROOT / "agent/templates/seafile_weekly_report.json").read_text(encoding="utf-8"))
    fetch = template["dsl"]["components"]["Seafile:DailyFetch"]["obj"]["params"]
    publish = template["dsl"]["components"]["DatasetWrite:WeeklyPublish"]["obj"]["params"]
    production = template["dsl"]["components"]["ProductionData:WeeklyFetch"]["obj"]["params"]
    assert fetch["path"] == "/日报"
    assert re.fullmatch(fetch["filename_regex"], "李明-2026-10-26.md") is not None
    assert publish["output_format"] == "pdf"
    assert publish["production_data"] == "{ProductionData:WeeklyFetch@json}"
    assert publish["seafile_repo_id"] == "周报"
    assert publish["seafile_path"] == "/"
    assert production["filename_regex"].endswith("sql(?:\\.gz)?$")
    assert "ProductionData:WeeklyFetch@formalized_content" in template["dsl"]["components"]["Agent:WeeklySynthesizer"]["obj"]["params"]["prompts"][0]["content"]
    graph_publish = next(node for node in template["dsl"]["graph"]["nodes"] if node["id"] == "DatasetWrite:WeeklyPublish")
    assert graph_publish["data"]["form"]["output_format"] == "pdf"
    assert graph_publish["data"]["form"]["seafile_repo_id"] == "周报"
    assert any(node["id"] == "ProductionData:WeeklyFetch" for node in template["dsl"]["graph"]["nodes"])
    agent = template["dsl"]["components"]["Agent:WeeklySynthesizer"]["obj"]["params"]
    graph_agent = next(node for node in template["dsl"]["graph"]["nodes"] if node["id"] == "Agent:WeeklySynthesizer")
    assert agent == graph_agent["data"]["form"]
    for tool in agent["tools"]:
        graph_tool = next(node for node in template["dsl"]["graph"]["nodes"] if node["id"] == tool["id"])
        assert tool["params"]["sys_prompt"] == graph_tool["data"]["form"]["sys_prompt"]


def test_compose_ships_configured_seafile_profile():
    compose = (ROOT / "docker/docker-compose-base.yml").read_text(encoding="utf-8")
    init = (ROOT / "docker/seafile/init-libraries.sh").read_text(encoding="utf-8")
    assert "profiles:\n      - seafile" in compose
    assert "seafileltd/seafile-mc:13.0-latest" in compose
    assert "redis:7-alpine" in compose
    assert "SEAFILE_ADMIN_EMAIL=${SEAFILE_ADMIN_EMAIL:-ragflow@localhost}" in compose
    assert "SEAFILE_DAILY_LIBRARY=${SEAFILE_DAILY_LIBRARY:-日报}" in compose
    assert "SEAFILE_WEEKLY_LIBRARY=${SEAFILE_WEEKLY_LIBRARY:-周报}" in compose
    assert "SEAFILE_DATABASE_LIBRARY=${SEAFILE_DATABASE_LIBRARY:-数据库镜像}" in compose
    assert "ensure_library" in init
    assert "${SEAFILE_DAILY_LIBRARY:-日报}" in init
    assert "${SEAFILE_DATABASE_LIBRARY:-数据库镜像}" in init


def test_only_reviewed_report_reaches_pdf_publishing_and_user_response():
    dsl = json.loads((ROOT / "agent/templates/seafile_weekly_report.json").read_text(encoding="utf-8"))["dsl"]
    components = dsl["components"]
    review = components["Agent:ReportReview"]
    writer = components["DatasetWrite:WeeklyPublish"]
    assert components["Agent:WeeklySynthesizer"]["downstream"] == ["StringTransform:DraftReport"]
    assert components["StringTransform:DraftReport"]["downstream"] == ["Agent:ReportReview"]
    assert review["upstream"] == ["StringTransform:DraftReport"]
    assert review["downstream"] == ["Agent:ReportRevision"]
    assert review["obj"]["params"]["max_rounds"] == 1
    assert "{StringTransform:DraftReport@result}" in review["obj"]["params"]["prompts"][0]["content"]
    assert "{ProductionData:WeeklyFetch@formalized_content}" in review["obj"]["params"]["prompts"][0]["content"]
    revision = components["Agent:ReportRevision"]
    assert revision["upstream"] == ["Agent:ReportReview"]
    assert revision["obj"]["params"]["max_rounds"] == 1
    assert "{Agent:ReportReview@structured}" in revision["obj"]["params"]["prompts"][0]["content"]
    final = components["Agent:FinalReview"]
    assert revision["downstream"] == ["StringTransform:FinalReport"]
    assert components["StringTransform:FinalReport"]["downstream"] == ["Agent:FinalReview"]
    assert final["upstream"] == ["StringTransform:FinalReport"]
    assert final["downstream"] == ["DatasetWrite:WeeklyPublish"]
    assert writer["upstream"] == ["Agent:FinalReview"]
    assert writer["obj"]["params"]["final_review"] == "{Agent:FinalReview@structured}"
    assert writer["obj"]["params"]["daily_data"] == "{Seafile:DailyFetch@json}"
    assert components["ProductionData:WeeklyFetch"]["obj"]["params"]["daily_data"] == "{Seafile:DailyFetch@json}"
    assert writer["obj"]["params"]["content"] == "{StringTransform:FinalReport@result}"
    assert "issues" in review["obj"]["params"]["outputs"]["structured"]["required"]
    response = components["Message:Summary"]["obj"]["params"]["content"][0]
    assert "{StringTransform:FinalReport@result}" in response
    assert "{Agent:WeeklySynthesizer@content}" not in response
    edges = {(edge["source"], edge["target"]) for edge in dsl["graph"]["edges"]}
    assert ("Agent:WeeklySynthesizer", "DatasetWrite:WeeklyPublish") not in edges
    assert ("Agent:WeeklySynthesizer", "StringTransform:DraftReport") in edges
    assert ("StringTransform:DraftReport", "Agent:ReportReview") in edges
    assert ("Agent:ReportReview", "Agent:ReportRevision") in edges
    assert ("Agent:ReportRevision", "StringTransform:FinalReport") in edges
    assert ("StringTransform:FinalReport", "Agent:FinalReview") in edges
    assert ("Agent:FinalReview", "DatasetWrite:WeeklyPublish") in edges


def test_report_actions_render_only_supported_evidence_checks():
    dsl = json.loads((ROOT / "agent/templates/seafile_weekly_report.json").read_text(encoding="utf-8"))["dsl"]
    script = dsl["components"]["StringTransform:FinalReport"]["obj"]["params"]["script"]
    template = SandboxedEnvironment().from_string(script.replace("{Agent:ReportRevision@structured.actions}", "action_codes"))
    content = template.render(action_codes="quality,unsafe_unverified_instruction")
    assert "质量负责人核对涉及批次的检验结论和放行凭据" in content
    assert "生产计划负责人" not in content
    assert "unsafe_unverified_instruction" not in content


def test_the_portal_reaches_compose_only_through_the_all_in_one_override():
    """The default bundle is RAGFlow only.

    docker-compose.yml used to publish the 智盛 portal on the application
    service. A bundle deployed to a host that still ran the old portal
    container therefore could not bind that port, and the upgrade failed. The
    portal now reaches Compose only through the all-in-one override.
    """
    compose = (ROOT / "docker/docker-compose.yml").read_text(encoding="utf-8")
    override = (ROOT / "docker/docker-compose.all-in-one.yml").read_text(encoding="utf-8")
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    bundle = (ROOT / "tools/scripts/build_docker_bundle.ps1").read_text(encoding="utf-8")

    # Nothing portal-shaped in the default file: no service, no port, no env.
    # 8080 is the portal's container port; a new :8080 listener has to extend
    # this test rather than slip in.
    assert "vivarly" not in compose
    assert "VIVARLY" not in compose
    assert "8080" not in compose
    assert "PORTAL_HTTP_PORT" not in compose

    # The all-in-one target adds exactly that back, explicitly. Every service the
    # override names must exist in the base file, or the merge would define a new
    # service instead of extending the application container.
    for service in ("ragflow-cpu:", "ragflow-gpu:"):
        assert service in compose
        assert service in override
    assert "${VIVARLY_PORT:-18080}:8080" in override
    assert 'PORTAL_HTTP_PORT: "8080"' in override
    assert "RAGFLOW_BASE_URL: http://127.0.0.1:9380" in override
    assert "VIVARLY_ADMIN_USER" in override

    # The portal is baked into the all-in-one image from build-time inputs, so it
    # is no longer a bundle input.
    assert "COPY docker/all-in-one/portal.conf /etc/apache2/sites-available/portal.conf" in dockerfile
    assert "COPY docker/all-in-one/php.ini /etc/php/8.3/apache2/conf.d/99-portal.ini" in dockerfile
    assert "docker/vivarly" not in dockerfile
    assert not (ROOT / "docker/vivarly").exists()
    assert (ROOT / "docker/all-in-one/php.ini").is_file()
    assert (ROOT / "docker/all-in-one/portal.conf").is_file()

    # The bundle builds no portal image and copies no portal directory, rejects
    # the retired profile, and carries the override the all-in-one portal needs.
    assert "ragflow-vivarly" not in bundle
    assert "docker/vivarly" not in bundle
    assert "no longer supported" in bundle
    assert "docker-compose.all-in-one.yml" in bundle
