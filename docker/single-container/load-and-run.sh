#!/usr/bin/env bash
set -euo pipefail
root=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
cd "$root"
sha256sum -c SHA256SUMS

image=$(cat image.txt)
container=${RAGFLOW_CONTAINER_NAME:-zsre}
volume=${RAGFLOW_DATA_VOLUME:-ragflow_single_data}
seafile_port=${SEAFILE_PORT:-8082}
seafile_host=${SEAFILE_SERVER_HOSTNAME:-172.20.1.131:${seafile_port}}
mode=${1:-}
if [ "$#" -gt 1 ] || { [ -n "$mode" ] && [ "$mode" != "--reuse-data" ]; }; then
  echo "Usage: bash load-and-run.sh [--reuse-data]" >&2
  exit 2
fi

if docker container inspect "$container" >/dev/null 2>&1; then
  echo "Container $container already exists. See README.md for an update." >&2
  exit 1
fi
create_volume=0
if docker volume inspect "$volume" >/dev/null 2>&1; then
  if [ "$mode" != "--reuse-data" ]; then
    echo "Volume $volume already exists. Follow the update instructions in README.md." >&2
    exit 1
  fi
else
  if [ "$mode" = "--reuse-data" ]; then
    echo "Volume $volume does not exist; refusing to create an empty volume for an update." >&2
    exit 1
  fi
  create_volume=1
fi

docker image load --input image.tar
if [ "$create_volume" = 1 ]; then docker volume create "$volume" >/dev/null; fi
gpu_args=()
if [ "${OLLAMA_ENABLE_GPU:-0}" = 1 ]; then gpu_args=(--gpus all); fi
docker run -d --name "$container" --restart unless-stopped \
  "${gpu_args[@]}" \
  --mount "type=volume,source=$volume,target=/data" \
  -p "${RAGFLOW_WEB_PORT:-80}:80" \
  -p "${VIVARLY_PORT:-18080}:8080" \
  -p "${seafile_port}:8082" \
  -p "${RAGFLOW_API_PORT:-9380}:9380" \
  -p "${RAGFLOW_ADMIN_PORT:-9381}:9381" \
  -p "127.0.0.1:${EXPOSE_MYSQL_PORT:-3307}:3306" \
  -p "127.0.0.1:${OLLAMA_PORT:-11435}:11434" \
  -e "SEAFILE_SERVER_HOSTNAME=$seafile_host" \
  -e VIVARLY_RAGFLOW_API_KEY \
  "$image"

echo "The container is starting. Check: docker logs -f $container"
echo "Initial credentials are stored in /data/config/secrets.env inside the container."
