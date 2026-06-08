FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /opt/baxter

COPY packages/call-baxter /opt/baxter/call-baxter
COPY packages/tg-agent-cli /opt/baxter/tg-agent-cli
COPY infra/deploy/entrypoint-call-baxter.sh /usr/local/bin/call-baxter-container

RUN chmod +x /usr/local/bin/call-baxter-container \
    && pip install --no-cache-dir /opt/baxter/call-baxter /opt/baxter/tg-agent-cli

ENTRYPOINT ["/usr/local/bin/call-baxter-container"]
CMD ["--config-file", "/srv/config/call-baxter.yml", "--database-url", "/srv/data/cb.db", "--uds", "/srv/run/cb.sock"]
