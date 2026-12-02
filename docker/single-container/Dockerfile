ARG BASE_IMAGE=ragflow-single-base:local
FROM ${BASE_IMAGE} AS ragflow
FROM seafileltd/seafile-mc:13.0-latest AS seafile
FROM elasticsearch:8.11.3 AS search
FROM valkey/valkey:8 AS cache
FROM pgsty/silo:RELEASE.2026-08-06T00-00-00Z AS objectstore
FROM ollama/ollama:0.40.13 AS ollama

FROM ragflow AS single-container
USER root

RUN --mount=type=cache,id=ragflow_apt,target=/var/cache/apt,sharing=locked \
    printf '#!/bin/sh\nexit 101\n' > /usr/sbin/policy-rc.d && \
    chmod +x /usr/sbin/policy-rc.d && \
    apt-get update && \
    DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
      mysql-server mysql-client supervisor tini python3 python3-pymysql \
      libmariadb3 libmysqlclient21 libmemcached11t64 libldap2 libsasl2-2 procps && \
    rm -f /usr/sbin/policy-rc.d && \
    useradd --system --no-create-home --home-dir /usr/share/elasticsearch \
      --shell /usr/sbin/nologin ragflowes && \
    sed -i 's|include /etc/nginx/conf.d/ragflow.conf;|include /etc/nginx/conf.d/ragflow.conf;\n    include /etc/nginx/conf.d/seafile.conf;|' /etc/nginx/nginx.conf && \
    ln -s /data/seafile /shared && \
    rm -rf /var/lib/apt/lists/*
RUN unzip -q /root/nltk_data/corpora/wordnet.zip -d /root/nltk_data/corpora

COPY --from=seafile /opt/seafile /opt/seafile
COPY --from=seafile /scripts /scripts
COPY --from=seafile /usr/local/lib/python3.12/dist-packages /usr/local/lib/python3.12/dist-packages
COPY --from=seafile /usr/lib/python3/dist-packages /usr/lib/python3/dist-packages
COPY --from=search --chown=ragflowes:ragflowes /usr/share/elasticsearch /usr/share/elasticsearch
COPY --from=cache /usr/local/bin/valkey-server /usr/local/bin/valkey-server
COPY --from=cache /usr/local/bin/valkey-cli /usr/local/bin/valkey-cli
COPY --from=objectstore /usr/bin/silo /usr/local/bin/silo
COPY --from=ollama /bin/ollama /usr/bin/ollama
COPY --from=ollama /lib/ollama /usr/lib/ollama

COPY docker/single-container/entrypoint.sh /usr/local/bin/single-entrypoint
COPY docker/single-container/service.sh /usr/local/bin/single-service
COPY docker/single-container/healthcheck.sh /usr/local/bin/single-healthcheck
COPY docker/single-container/init-portal.php /usr/local/bin/init-portal.php
COPY docker/single-container/supervisord.conf /etc/supervisor/single-container.conf
COPY docker/single-container/seafile.nginx.conf /etc/nginx/conf.d/seafile.conf
COPY docker/seafile/init-libraries.sh /usr/local/bin/init-seafile-libraries
RUN chmod +x /usr/local/bin/single-entrypoint /usr/local/bin/single-service \
      /usr/local/bin/single-healthcheck /usr/local/bin/init-seafile-libraries

ENV SEAFILE_SERVER=seafile-server SEAFILE_VERSION=13.0.25 \
    OLLAMA_MODELS=/data/ollama OLLAMA_HOST=0.0.0.0:11434 NLTK_DATA=/root/nltk_data
VOLUME ["/data"]
EXPOSE 80 8080 8082 11434 3306 9380 9381
HEALTHCHECK --interval=30s --timeout=10s --start-period=10m --retries=3 \
    CMD ["/usr/local/bin/single-healthcheck"]
ENTRYPOINT ["/usr/bin/tini", "--", "/usr/local/bin/single-entrypoint"]
