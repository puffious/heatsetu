FROM python:3.12-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PORT=8000 \
    DATABASE_PATH=/data/heatsetu.db

WORKDIR /app

# Install dependencies before application files so normal code changes reuse
# the slower dependency layer.
COPY requirements.txt ./
RUN pip install --no-cache-dir --upgrade pip \
    && pip install --no-cache-dir -r requirements.txt

RUN groupadd --system heatsetu \
    && useradd --system --gid heatsetu --home-dir /app heatsetu \
    && mkdir -p /data \
    && chown heatsetu:heatsetu /data

COPY --chown=heatsetu:heatsetu app.py run.py simulate.py ./
COPY --chown=heatsetu:heatsetu heatsetu_server/ ./heatsetu_server/
COPY --chown=heatsetu:heatsetu static/ ./static/

USER heatsetu

VOLUME ["/data"]
EXPOSE 8000

HEALTHCHECK --interval=10s --timeout=3s --start-period=10s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=2).read()"

CMD ["python", "run.py"]
