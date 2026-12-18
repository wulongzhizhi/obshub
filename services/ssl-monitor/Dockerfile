FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    SSL_STATE_DIR=/state

WORKDIR /app
COPY requirements.txt /tmp/requirements.txt
RUN python -m pip install --no-cache-dir -r /tmp/requirements.txt \
    && install -d -m 0755 /state

COPY app.py cert_parser.py console.html ./

CMD ["python", "-B", "app.py", "--host", "0.0.0.0", "--port", "19690"]
