FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /opt/baxter

COPY packages/call-baxter /opt/baxter/call-baxter
COPY packages/tg-agent-cli /opt/baxter/tg-agent-cli
COPY packages/wordpress-plugin /opt/baxter/wordpress-plugin
COPY docker/entrypoint-call-baxter.sh /usr/local/bin/call-baxter-container

RUN chmod +x /usr/local/bin/call-baxter-container \
    && pip install --no-cache-dir \
      /opt/baxter/call-baxter \
      /opt/baxter/tg-agent-cli \
      /opt/baxter/wordpress-plugin

RUN groupadd --system --gid 10001 call-baxter \
    && useradd --system --uid 10001 --gid call-baxter --home-dir /srv call-baxter \
    && mkdir -p /srv/run /srv/data /srv/rules.d /srv/data/tg-media /srv/config \
    && chown -R call-baxter:call-baxter /srv

USER call-baxter

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD call-baxter --config-file /srv/config/call-baxter.yml --daemon-url http+unix:///srv/run/cb.sock health >/dev/null || exit 1

ENTRYPOINT ["/usr/local/bin/call-baxter-container"]
CMD ["--config-file", "/srv/config/call-baxter.yml", "--database-url", "/srv/data/cb.db", "--uds", "/srv/run/cb.sock"]
