#!/usr/bin/env bash
set -euo pipefail
curl -fsS http://127.0.0.1/api/v1/system/version >/dev/null
curl -fsS http://127.0.0.1:8080/views/login.php >/dev/null
curl -fsS http://127.0.0.1:8082/api2/ping/ | grep -q pong
curl -fsS http://127.0.0.1:11434/api/tags >/dev/null
