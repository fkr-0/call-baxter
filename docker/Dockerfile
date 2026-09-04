FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOME=/srv/data/home \
    XDG_CONFIG_HOME=/srv/data/xdg/config \
    XDG_DATA_HOME=/srv/data/xdg/data \
    XDG_CACHE_HOME=/srv/data/xdg/cache \
    XDG_STATE_HOME=/srv/data/xdg/state

WORKDIR /opt/baxter

COPY packages/call-baxter /opt/baxter/call-baxter
COPY packages/tg-agent-cli /opt/baxter/tg-agent-cli
COPY packages/wordpress-plugin /opt/baxter/wordpress-plugin
COPY packages/social-plugin /opt/baxter/social-plugin

RUN pip install --no-cache-dir \
      /opt/baxter/call-baxter \
      /opt/baxter/tg-agent-cli \
      /opt/baxter/wordpress-plugin \
      /opt/baxter/social-plugin

# Install the daemon entrypoint and a convenience `cb` wrapper after pip so the
# wrapper remains the authoritative /usr/local/bin/cb executable.
COPY docker/entrypoint-call-baxter.sh /usr/local/bin/call-baxter-container
COPY docker/entrypoint-cb.sh /usr/local/bin/cb

RUN chmod +x /usr/local/bin/call-baxter-container /usr/local/bin/cb

RUN groupadd --system --gid 10001 call-baxter \
    && useradd --system --uid 10001 --gid call-baxter --home-dir /srv/data/home call-baxter \
    && mkdir -p /srv/run /srv/data /srv/rules.d /srv/data/tg-media /srv/config \
      /srv/data/home /srv/data/xdg/config /srv/data/xdg/data /srv/data/xdg/cache /srv/data/xdg/state \
    && chown -R call-baxter:call-baxter /srv

USER call-baxter

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD call-baxter --config-file /srv/config/call-baxter.yml --daemon-url http+unix:///srv/run/cb.sock health >/dev/null || exit 1

ENTRYPOINT ["/usr/local/bin/call-baxter-container"]
CMD ["--config-file", "/srv/config/call-baxter.yml", "--database-url", "/srv/data/cb.db", "--uds", "/srv/run/cb.sock"]
