"""Exercise a disposable single-container installation before and after restart."""

import argparse
import io
import os
import subprocess
import time

from minio import Minio
import pymysql
import requests


session = requests.Session()
session.trust_env = False
marker = b"single-container-persistence-probe\n"


def request(method, url, **kwargs):
    response = session.request(method, url, timeout=10, **kwargs)
    response.raise_for_status()
    return response


def seafile_repo():
    base = "http://127.0.0.1:8082"
    for _ in range(60):
        try:
            token = request(
                "POST",
                f"{base}/api2/auth-token/",
                data={"username": "ragflow@localhost", "password": os.environ["SEAFILE_ADMIN_PASSWORD"]},
            ).json()["token"]
            headers = {"Authorization": f"Token {token}"}
            repos = request("GET", f"{base}/api2/repos/", headers=headers).json()
            names = [item["name"] for item in repos]
            defaults = ("日报", "周报", "数据库镜像")
            assert all(names.count(name) <= 1 for name in defaults), "duplicate Seafile libraries"
            if all(names.count(name) == 1 for name in defaults):
                return base, headers, next(item["id"] for item in repos if item["name"] == "日报")
        except (requests.RequestException, KeyError, ValueError):
            pass
        time.sleep(2)
    raise RuntimeError("Seafile administrator or default library is not ready")


def main(write):
    request("GET", "http://127.0.0.1/api/v1/system/version")
    login = request(
        "POST",
        "http://127.0.0.1:8080/api.php?action=login",
        json={"account": "admin", "password": os.environ["VIVARLY_ADMIN_PASSWORD"]},
    ).json()
    assert login.get("code") == 0, "智盛 login failed"
    assert request("GET", "http://127.0.0.1:11434/api/tags").json().get("models") == []
    print("RAGFlow, 智盛 login and empty Ollama: OK", flush=True)

    database = pymysql.connect(host="127.0.0.1", user="root", password=os.environ["MYSQL_PASSWORD"], autocommit=True)
    with database.cursor() as cursor:
        if write:
            cursor.execute("CREATE DATABASE IF NOT EXISTS codex_single_probe")
            cursor.execute("CREATE TABLE IF NOT EXISTS codex_single_probe.marker (id INT PRIMARY KEY, value VARCHAR(64))")
            cursor.execute("REPLACE INTO codex_single_probe.marker VALUES (1, %s)", ("persist-ok",))
        cursor.execute("SELECT value FROM codex_single_probe.marker WHERE id=1")
        assert cursor.fetchone()[0] == "persist-ok"
    database.close()
    print("MySQL: OK", flush=True)

    cache_env = dict(os.environ, REDISCLI_AUTH=os.environ["REDIS_PASSWORD"])
    cache_command = ["valkey-cli", "-h", "127.0.0.1", "-n", "1", "--raw"]
    if write:
        subprocess.run(
            cache_command + ["SET", "codex:single:probe", "persist-ok"], env=cache_env, check=True, capture_output=True
        )
    result = subprocess.run(
        cache_command + ["GET", "codex:single:probe"], env=cache_env, check=True, capture_output=True
    )
    assert result.stdout.strip() == b"persist-ok"
    print("Valkey: OK", flush=True)

    search = "http://127.0.0.1:9200/codex-single-probe"
    if write:
        response = session.put(search, timeout=10)
        if response.status_code != 400:
            response.raise_for_status()
        request("PUT", f"{search}/_doc/1?refresh=true", json={"value": "persist-ok"})
    assert request("GET", f"{search}/_doc/1").json()["_source"]["value"] == "persist-ok"
    print("Elasticsearch: OK", flush=True)

    storage = Minio("127.0.0.1:9000", access_key="rag_flow", secret_key=os.environ["MINIO_PASSWORD"], secure=False)
    if write:
        if not storage.bucket_exists("codex-single-probe"):
            storage.make_bucket("codex-single-probe")
        storage.put_object("codex-single-probe", "probe.txt", io.BytesIO(marker), len(marker))
    response = storage.get_object("codex-single-probe", "probe.txt")
    try:
        assert response.read() == marker
    finally:
        response.close()
        response.release_conn()
    print("Object storage: OK", flush=True)

    base, headers, repo = seafile_repo()
    if write:
        link = request("GET", f"{base}/api2/repos/{repo}/upload-link/", headers=headers).json()
        request("POST", link, files={"file": ("codex-single-probe.txt", marker)}, data={"parent_dir": "/"})
    entries = request("GET", f"{base}/api2/repos/{repo}/dir/", headers=headers, params={"p": "/"}).json()
    assert any(item["name"] == "codex-single-probe.txt" for item in entries)
    print("Seafile upload: OK", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=("write", "verify"))
    args = parser.parse_args()
    try:
        main(args.mode == "write")
    except Exception as exc:
        detail = f": {exc}" if isinstance(exc, AssertionError) and str(exc) else ""
        print(f"Single-container probe failed: {type(exc).__name__}{detail}")
        raise SystemExit(1) from None
