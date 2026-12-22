FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    SSL_STATE_DIR=/state

WORKDIR /app
ARG PIP_INDEX_URL=""
COPY requirements.txt /tmp/requirements.txt
RUN python -m pip install --no-cache-dir ${PIP_INDEX_URL:+-i $PIP_INDEX_URL} -r /tmp/requirements.txt \
    && install -d -m 0755 /state

COPY app.py cert_parser.py console.html ./

EXPOSE 19690
HEALTHCHECK --interval=20s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:19690/health', timeout=3).close()" || exit 1
CMD ["python", "-B", "app.py", "--host", "0.0.0.0", "--port", "19690"]
