FROM python:3.12-slim

RUN apt-get update && apt-get install -y --no-install-recommends git openssl ca-certificates && rm -rf /var/lib/apt/lists/* \
    && useradd -m -u 1000 iris

WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY core/ ./core/
COPY agents/ ./agents/
COPY locales/ ./locales/
COPY openbot/ ./openbot/
COPY config/*.example.yml ./config/

RUN pip install --no-cache-dir ".[yaml,semantic]" && mkdir -p /data && chown -R iris:iris /app /data

USER iris
ENV IRIS_DB_PATH=/data/iris.db \
    IRIS_HEALTH_HOST=127.0.0.1 \
    IRIS_HEALTH_PORT=9108

HEALTHCHECK --interval=30s --timeout=5s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:9108/readyz', timeout=3)"

CMD ["python", "-m", "agents.iris", "--run"]
