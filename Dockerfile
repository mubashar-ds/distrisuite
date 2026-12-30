# Hosted synthetic demonstration. See docs/hosted-demo-deployment.md.
FROM ghcr.io/astral-sh/uv:0.14.0@sha256:63f073253f2826c7776cfd6072c08003422c4ada0ed87c7edc734ad2358f2c7f AS uv

FROM python:3.12-slim-trixie@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76 AS packages
COPY --from=uv /uv /usr/local/bin/uv
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN UV_PYTHON_DOWNLOADS=never UV_LINK_MODE=copy \
    uv sync --locked --no-default-groups --group hosted --no-cache --compile-bytecode

FROM python:3.12-slim-trixie@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76
# PostgreSQL 18 from the project's own signed repository. Never start a system cluster.
ADD --checksum=sha256:0144068502a1eddd2a0280ede10ef607d1ec592ce819940991203941564e8e76 \
    https://www.postgresql.org/media/keys/ACCC4CF8.asc /usr/share/keyrings/pgdg.asc
RUN set -eu; \
    chmod 0644 /usr/share/keyrings/pgdg.asc; \
    echo "deb [signed-by=/usr/share/keyrings/pgdg.asc] https://apt.postgresql.org/pub/repos/apt trixie-pgdg main" \
        > /etc/apt/sources.list.d/pgdg.list; \
    mkdir -p /etc/postgresql-common; \
    echo "create_main_cluster = false" > /etc/postgresql-common/createcluster.conf; \
    apt-get update; \
    apt-get install -y --no-install-recommends postgresql-18 tini; \
    rm -rf /var/lib/apt/lists/* /var/log/apt /var/log/dpkg.log; \
    /usr/lib/postgresql/18/bin/postgres --version | grep -F "PostgreSQL) 18."; \
    groupadd --gid 10001 distri; \
    useradd --uid 10001 --gid 10001 --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin distri; \
    install -d -o 10001 -g 10001 -m 0700 /var/lib/distrisuite

WORKDIR /app
COPY --from=packages /app/.venv /app/.venv
COPY . .
RUN /app/.venv/bin/python -m compileall -q build_demo.py distri demo hosted integration scripts migrations

ENV PATH=/app/.venv/bin:/usr/local/bin:/usr/bin:/bin \
    PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 \
    DISTRI_DEMO_BIND=0.0.0.0 DISTRI_DEMO_PORT=8080 \
    DISTRI_DEMO_PG_BIN=/usr/lib/postgresql/18/bin \
    DISTRI_DEMO_STATE_DIR=/var/lib/distrisuite/workspaces
USER 10001:10001
EXPOSE 8080
STOPSIGNAL SIGTERM
# tini adopts and reaps the database servers.
ENTRYPOINT ["tini", "--"]
CMD ["python", "-m", "hosted"]
