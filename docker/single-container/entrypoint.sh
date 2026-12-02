#!/usr/bin/env bash
set -euo pipefail

umask 077
mkdir -p /data/config /data/mysql /data/redis /data/objectstore /data/search \
  /data/seafile/seafile /data/ollama /data/logs /run/mysqld /opt/seafile/pids
rm -f /opt/seafile/pids/*.pid
secrets=/data/config/secrets.env
random_secret() { od -An -N24 -tx1 /dev/urandom | tr -d ' \n'; }

if [ ! -f "$secrets" ]; then
  tmp=$(mktemp /data/config/secrets.XXXXXX)
  for key in MYSQL_PASSWORD REDIS_PASSWORD MINIO_PASSWORD SEAFILE_MYSQL_DB_PASSWORD \
      VIVARLY_ADMIN_PASSWORD SEAFILE_ADMIN_PASSWORD SEAFILE_JWT_PRIVATE_KEY; do
    value=${!key:-$(random_secret)}
    printf 'export %s=%q\n' "$key" "$value" >> "$tmp"
  done
  mv "$tmp" "$secrets"
fi
# The first-start credentials remain paired with the persistent databases.
source "$secrets"

export MYSQL_HOST=127.0.0.1 MYSQL_PORT=3306 MYSQL_DBNAME=rag_flow
export MINIO_HOST=127.0.0.1 MINIO_USER="${MINIO_USER:-rag_flow}"
export REDIS_HOST=127.0.0.1 REDIS_PORT=6379 ES_HOST=127.0.0.1
export DOC_ENGINE=elasticsearch DB_TYPE=mysql API_PROXY_SCHEME=python
export DB_HOST=127.0.0.1 DB_PORT=3306 DB_NAME="${VIVARLY_DB_NAME:-vivarly_db}"
export DB_USER=root DB_PASS="$MYSQL_PASSWORD"
export RAGFLOW_BASE_URL=http://127.0.0.1:9380
export RAGFLOW_API_KEY="${VIVARLY_RAGFLOW_API_KEY:-}"
export VIVARLY_ADMIN_USER="${VIVARLY_ADMIN_USER:-admin}"
export VIVARLY_ADMIN_EMAIL="${VIVARLY_ADMIN_EMAIL:-admin@localhost}"
export SEAFILE_SERVER_HOSTNAME="${SEAFILE_SERVER_HOSTNAME:-172.20.1.131:8082}"
export SEAFILE_SERVER_PROTOCOL=http SEAFILE_MYSQL_DB_HOST=127.0.0.1 SEAFILE_MYSQL_DB_PORT=3306
export SEAFILE_MYSQL_DB_USER=seafile INIT_SEAFILE_MYSQL_ROOT_PASSWORD="$MYSQL_PASSWORD"
export SEAFILE_ADMIN_EMAIL="${SEAFILE_ADMIN_EMAIL:-ragflow@localhost}"
export INIT_SEAFILE_ADMIN_EMAIL="$SEAFILE_ADMIN_EMAIL" INIT_SEAFILE_ADMIN_PASSWORD="$SEAFILE_ADMIN_PASSWORD"
export JWT_PRIVATE_KEY="$SEAFILE_JWT_PRIVATE_KEY" CACHE_PROVIDER=redis FILESERVER_PORT=8083
export TIME_ZONE="${TIME_ZONE:-Asia/Shanghai}" ES_JAVA_OPTS="${ES_JAVA_OPTS:--Xms512m -Xmx512m}"
export LANG=C.UTF-8 LC_ALL=C.UTF-8

chown mysql:mysql /data/mysql /run/mysqld
chown ragflowes:ragflowes /data/search
chmod 1777 /tmp
exec /usr/bin/supervisord -n -c /etc/supervisor/single-container.conf
