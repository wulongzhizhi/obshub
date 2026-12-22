FROM python:3.11-slim

LABEL org.opencontainers.image.title="yxl-slim"

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    RD_STATE_DIR=/state \
    RD_INGEST_MODE=kafka \
    RD_FLOW_ENABLED=1 \
    RD_SYSLOG_ENABLED=0

WORKDIR /app
ARG PIP_INDEX_URL=""
COPY requirements.txt /tmp/requirements.txt
RUN python -m pip install --no-cache-dir ${PIP_INDEX_URL:+-i $PIP_INDEX_URL} -r /tmp/requirements.txt \
    && groupadd --gid 10001 rdlog \
    && useradd --uid 10001 --gid 10001 --no-create-home rdlog \
    && install -d -m 0700 -o rdlog -g rdlog /state

COPY --chown=10001:10001 app.py console.html fusion.html n9e_yxl_menu.js yxl_embed.css VERSION ./
COPY --chown=10001:10001 static/ ./static/
COPY --chown=10001:10001 n9e_bridge/ ./n9e_bridge/
COPY --chown=10001:10001 engine/ ./engine/
COPY --chown=10001:10001 formats/ ./formats/

USER 10001:10001
EXPOSE 19680
HEALTHCHECK --interval=20s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:19680/rd/health', timeout=3).close()" || exit 1
CMD ["python", "-B", "app.py", "--role", "admin", "--host", "0.0.0.0", "--port", "19680"]
