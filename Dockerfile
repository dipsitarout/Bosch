# Single-service image for hosted deployment (Render / Railway): the API also serves the built UI.
# Local multi-container setup stays in docker-compose.yml (backend + nginx frontend).
FROM node:20-alpine AS ui
WORKDIR /src
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PYTHONUTF8=1 PIP_NO_CACHE_DIR=1 \
    LOGPULSE_HOME=/app LOGPULSE_DATA_DIR=/data HF_HOME=/opt/hf
RUN apt-get update && apt-get install -y --no-install-recommends curl libgomp1 && rm -rf /var/lib/apt/lists/*
WORKDIR /app/backend
RUN pip install --index-url https://download.pytorch.org/whl/cpu torch==2.10.0
COPY backend/requirements.txt ./
RUN pip install -r requirements.txt
RUN python -c "from sentence_transformers import SentenceTransformer; SentenceTransformer('sentence-transformers/all-MiniLM-L6-v2')" \
    || echo "embedding model not downloaded - TF-IDF fallback will be used"
ENV HF_HUB_OFFLINE=1
COPY backend/logpulse ./logpulse
COPY --from=ui /src/dist /app/frontend/dist
RUN useradd --create-home --uid 10001 logpulse && mkdir -p /data && chown -R logpulse /data /app
EXPOSE 8000
# Starts as root only to hand the mounted disk to the app user (platform disks can mount root-owned), then drops privileges:
# 1) unpack the processed-data bundle on first start (no-op if present), 2) serve on the platform's $PORT.
CMD ["sh", "-c", "chown -R logpulse /data && exec setpriv --reuid=10001 --regid=10001 --init-groups sh -c 'python -m logpulse.bootstrap && exec uvicorn logpulse.api:app --host 0.0.0.0 --port ${PORT:-8000} --proxy-headers --forwarded-allow-ips=*'"]
