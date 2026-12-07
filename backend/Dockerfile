# LogPulse backend (FastAPI). Build context: ./backend
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PYTHONUTF8=1 \
    PIP_NO_CACHE_DIR=1 \
    LOGPULSE_HOME=/app LOGPULSE_DATA_DIR=/data \
    HF_HOME=/opt/hf

RUN apt-get update && apt-get install -y --no-install-recommends curl libgomp1 && rm -rf /var/lib/apt/lists/*
WORKDIR /app/backend

# CPU-only torch keeps the image small; the rest is pinned in requirements.txt
RUN pip install --index-url https://download.pytorch.org/whl/cpu torch==2.10.0
COPY requirements.txt requirements-dev.txt ./
RUN pip install -r requirements-dev.txt

# Bake the advisor's embedding model into the image so the container works offline.
# If the download fails the advisor falls back to TF-IDF retrieval at runtime (it says so in /api/advisor/status).
RUN python -c "from sentence_transformers import SentenceTransformer; SentenceTransformer('sentence-transformers/all-MiniLM-L6-v2')" \
    || echo "embedding model not downloaded - TF-IDF fallback will be used"
ENV HF_HUB_OFFLINE=1

COPY logpulse ./logpulse
COPY tests ./tests
COPY pytest.ini ./

RUN useradd --create-home --uid 10001 logpulse && mkdir -p /data && chown -R logpulse /data /app
USER logpulse
VOLUME ["/data"]
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=5 CMD curl -fsS http://localhost:8000/api/health || exit 1
CMD ["uvicorn", "logpulse.api:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers"]
