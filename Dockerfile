FROM python:3.13.12-slim@sha256:f1927c75e81efd1e091dbd64b6c0ecaa5630b38635a3d1c04034ac636e1f94c8
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /app
COPY requirements.lock.txt ./
RUN python -m pip install --no-cache-dir --only-binary=:all: -r requirements.lock.txt \
    && python -m pip check \
    && useradd --uid 10001 --create-home --shell /usr/sbin/nologin gateway \
    && mkdir -p /app/data && chown gateway:gateway /app/data
COPY alembic.ini ./
COPY gateway/ ./gateway/
COPY migrations/ ./migrations/
COPY static/ ./static/
COPY scripts/start.py ./scripts/start.py
ENV APP_ENV=production DATA_DIR=/app/data
USER 10001
EXPOSE 8000
CMD ["python", "scripts/start.py", "--production"]
