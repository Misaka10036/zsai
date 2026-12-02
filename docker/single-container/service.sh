#!/usr/bin/env bash
set -euo pipefail

wait_for() {
  local label=$1
  shift
  for _ in $(seq 1 300); do
    if "$@" >/dev/null 2>&1; then return 0; fi
    sleep 2
  done
  echo "Timed out waiting for $label" >&2
  return 1
}

case "$1" in
  mysql)
    if [ ! -f /data/mysql/.single-initialized ]; then
      if [ -d /data/mysql/mysql ]; then
        echo 'MySQL data exists without the initialization marker; refusing to overwrite it.' >&2
        exit 1
      fi
      mysqld --initialize-insecure --user=mysql --datadir=/data/mysql
      mysqld --user=mysql --datadir=/data/mysql --skip-networking --daemonize \
        --socket=/run/mysqld/init.sock --pid-file=/run/mysqld/init.pid \
        --log-error=/data/mysql/init.err --default-authentication-plugin=mysql_native_password
      wait_for mysql-init mysqladmin --socket=/run/mysqld/init.sock -uroot ping
      /ragflow/.venv/bin/python - <<'PY'
import os
import pymysql

db = pymysql.connect(unix_socket='/run/mysqld/init.sock', user='root', autocommit=True)
with db.cursor() as cur:
    password = os.environ['MYSQL_PASSWORD']
    cur.execute("ALTER USER 'root'@'localhost' IDENTIFIED WITH mysql_native_password BY %s", (password,))
    cur.execute("CREATE USER IF NOT EXISTS 'root'@'%%' IDENTIFIED WITH mysql_native_password BY %s", (password,))
    cur.execute("ALTER USER 'root'@'%%' IDENTIFIED WITH mysql_native_password BY %s", (password,))
    cur.execute("GRANT ALL PRIVILEGES ON *.* TO 'root'@'%' WITH GRANT OPTION")
    cur.execute("CREATE DATABASE IF NOT EXISTS rag_flow CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci")
db.close()
PY
      MYSQL_PWD="$MYSQL_PASSWORD" mysqladmin --socket=/run/mysqld/init.sock -uroot shutdown
      touch /data/mysql/.single-initialized
    fi
    exec mysqld --user=mysql --datadir=/data/mysql --socket=/run/mysqld/mysqld.sock \
      --pid-file=/run/mysqld/mysqld.pid --bind-address=0.0.0.0 --port=3306 \
      --character-set-server=utf8mb4 --collation-server=utf8mb4_unicode_ci \
      --default-authentication-plugin=mysql_native_password --max_connections=1000 \
      --log-error=/data/mysql/mysql.err
    ;;
  cache)
    exec valkey-server --bind 127.0.0.1 --port 6379 --requirepass "$REDIS_PASSWORD" \
      --dir /data/redis --appendonly yes --maxmemory 128mb --maxmemory-policy volatile-lru
    ;;
  objectstore)
    export MINIO_ROOT_USER="$MINIO_USER" MINIO_ROOT_PASSWORD="$MINIO_PASSWORD"
    exec silo server --address 127.0.0.1:9000 --console-address 127.0.0.1:9001 /data/objectstore
    ;;
  search)
    export ES_PATH_CONF=/usr/share/elasticsearch/config
    exec su -s /bin/bash ragflowes -c 'exec /usr/share/elasticsearch/bin/elasticsearch \
      -Epath.data=/data/search -Enetwork.host=127.0.0.1 -Ediscovery.type=single-node \
      -Expack.security.enabled=false -Enode.store.allow_mmap=false'
    ;;
  ollama)
    exec /usr/bin/ollama serve
    ;;
  ragflow)
    wait_for mysql env MYSQL_PWD="$MYSQL_PASSWORD" mysqladmin -h 127.0.0.1 -uroot ping
    wait_for cache env REDISCLI_AUTH="$REDIS_PASSWORD" valkey-cli -h 127.0.0.1 ping
    wait_for objectstore curl -fsS http://127.0.0.1:9000/minio/health/live
    wait_for search curl -fsS http://127.0.0.1:9200/
    /usr/bin/php /usr/local/bin/init-portal.php
    cd /ragflow
    exec ./entrypoint.sh --enable-adminserver --init-model-provider-tables --workers=1
    ;;
  seafile)
    wait_for nginx curl -sS http://127.0.0.1:80/
    mkdir -p /shared/seafile
    PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin /scripts/create_data_links.sh
    export PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
    export PYTHON=/usr/bin/python3 PYTHONPATH=/scripts:/usr/local/lib/python3.12/dist-packages
    export SEAFILE_MYSQL_DB_CCNET_DB_NAME="${SEAFILE_MYSQL_DB_CCNET_DB_NAME:-ccnet_db}"
    export SEAFILE_MYSQL_DB_SEAFILE_DB_NAME="${SEAFILE_MYSQL_DB_SEAFILE_DB_NAME:-seafile_db}"
    export SEAFILE_MYSQL_DB_SEAHUB_DB_NAME="${SEAFILE_MYSQL_DB_SEAHUB_DB_NAME:-seahub_db}"
    unset MYSQL_USER
    /usr/bin/python3 - <<'PY'
from utils import wait_for_mysql
from bootstrap import init_seafile_server
wait_for_mysql()
init_seafile_server()
PY
    workers=${SEAFILE_WORKERS:-2}
    [[ "$workers" =~ ^[1-9][0-9]*$ ]] || { echo 'Invalid SEAFILE_WORKERS' >&2; exit 1; }
    sed -i -e 's/^daemon = True/daemon = False/' \
      -e "s/^workers = [0-9][0-9]*/workers = $workers/" /opt/seafile/conf/gunicorn.conf.py
    if /usr/bin/python3 /scripts/start.py; then status=0; else status=$?; fi
    /opt/seafile/seafile-server-13.0.25/seahub.sh stop >/dev/null 2>&1 || true
    /opt/seafile/seafile-server-13.0.25/seafile.sh stop >/dev/null 2>&1 || true
    exit "$status"
    ;;
  seafile-init)
    export SEAFILE_URL=http://127.0.0.1:8082
    exec /usr/local/bin/init-seafile-libraries
    ;;
  *) echo "Unknown service: $1" >&2; exit 2 ;;
esac
