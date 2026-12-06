##############################################
# SnapVault — Single-container Unraid build
##############################################

# ---- Stage 1: Build React frontend ----
FROM node:20-alpine AS frontend
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci --legacy-peer-deps
COPY . .
RUN npm run build

# ---- Stage 2: Production image ----
FROM python:3.12-slim

# Install nginx and supervisor
RUN apt-get update && \
    apt-get install -y --no-install-recommends \
      nginx supervisor ffmpeg \
      libheif-dev libde265-dev libffi-dev \
      libaom-dev libx265-dev && \
    rm -rf /var/lib/apt/lists/*

# Create data directories
RUN mkdir -p /data/photos /data/thumbnails /data/db /data/transcoded /data/converted

# ---- Python backend ----
WORKDIR /app/backend
COPY backend/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY backend/ .

# ---- Helper scripts (e.g. reddit_download.py, run with docker exec) ----
COPY scripts/ /app/scripts/

# ---- Frontend static files ----
COPY --from=frontend /app/dist /usr/share/nginx/html

# ---- Nginx config ----
COPY docker/nginx.conf /etc/nginx/sites-available/default

# ---- Supervisor config ----
COPY docker/supervisord.conf /etc/supervisor/conf.d/snapvault.conf

# Environment
ENV PHOTOS_DIR=/data/photos
ENV THUMB_DIR=/data/thumbnails
ENV DB_PATH=/data/db/snapvault.db
ENV TRANSCODE_DIR=/data/transcoded
ENV CONVERT_DIR=/data/converted
ENV UPLOAD_TMP_DIR=/data/transcoded/_downloads

EXPOSE 8080

# Health check
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/api/health', timeout=4)" || exit 1

CMD ["supervisord", "-n", "-c", "/etc/supervisor/conf.d/snapvault.conf"]
