# syntax=docker/dockerfile:1

FROM node:22-alpine AS frontend-builder
WORKDIR /build/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

FROM python:3.12-slim AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    COLAB_STUDIO_HOME=/data/studio \
    TZ=UTC

WORKDIR /app

# 安装系统基础工具与 Google Cloud CLI（bin/colab 与 bin/login 依赖）
RUN apt-get update && \
    apt-get install -y --no-install-recommends \
      bash \
      ca-certificates \
      coreutils \
      curl \
      gnupg \
      procps && \
    mkdir -p /etc/apt/keyrings && \
    curl -fsSL https://packages.cloud.google.com/apt/doc/apt-key.gpg \
      | gpg --dearmor -o /etc/apt/keyrings/cloud.google.gpg && \
    echo "deb [signed-by=/etc/apt/keyrings/cloud.google.gpg] https://packages.cloud.google.com/apt cloud-sdk main" \
      > /etc/apt/sources.list.d/google-cloud-sdk.list && \
    apt-get update && \
    apt-get install -y --no-install-recommends google-cloud-cli && \
    apt-get clean && \
    rm -rf /var/lib/apt/lists/*

# 安装后端依赖与 google-colab-cli
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt "google-colab-cli==0.8.1"

# 复制应用代码与前端构建产物
COPY backend/ ./backend/
COPY worker/ ./worker/
COPY bin/ ./bin/
COPY config.example.yaml .env.example ./
COPY --from=frontend-builder /build/frontend/dist ./frontend/dist

RUN chmod +x /app/bin/colab /app/bin/login /app/bin/whoami /app/bin/ingest /app/bin/adopt && \
    mkdir -p /data/studio/data /data/studio/.gcloud /data/studio/.colab

EXPOSE 3018

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
  CMD curl -fsS http://127.0.0.1:3018/health || exit 1

CMD ["python", "-m", "backend.run"]
