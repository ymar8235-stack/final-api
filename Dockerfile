# Final API + demo page. One image, because the ingest pipeline needs system
# packages Render's native Python runtime cannot install.
#
# Build context is the repository root; the application lives in backend/.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONPATH=/app

# tesseract-ocr-ara is the Arabic recognition model the ingest pipeline expects;
# libglib2.0-0 and libgomp1 are what pymupdf and scipy load at import.
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      tesseract-ocr tesseract-ocr-ara tesseract-ocr-eng \
      libglib2.0-0 libgomp1 \
      chromium fonts-noto-core \
 && rm -rf /var/lib/apt/lists/*

# Chromium flags a container needs, enforced here rather than remembered by the
# renderer. --disable-dev-shm-usage is the important one: a container's /dev/shm
# is 64 MB by default and headless Chrome crashes without this. These wrappers
# sit in /usr/local/bin, which precedes /usr/bin on PATH, so any caller that runs
# `chromium`, `chromium-browser`, `google-chrome` or `google-chrome-stable` gets
# them whether it knows about them or not.
RUN printf '%s\n' '#!/bin/sh' \
      'exec /usr/bin/chromium \' \
      '  --no-sandbox --disable-dev-shm-usage --disable-gpu --no-zygote \' \
      '  --renderer-process-limit=1 --js-flags=--max-old-space-size=192 "$@"' \
      > /usr/local/bin/chromium-container \
 && chmod +x /usr/local/bin/chromium-container \
 && for name in chromium chromium-browser google-chrome google-chrome-stable; do \
        ln -sf /usr/local/bin/chromium-container "/usr/local/bin/$name"; \
    done \
 && /usr/local/bin/chromium-container --version

WORKDIR /app

COPY backend/infra/requirements-api.txt ./infra/requirements-api.txt
COPY backend/requirements-ingest.txt ./
RUN pip install --no-cache-dir -r infra/requirements-api.txt -r requirements-ingest.txt

COPY backend/ .

# One tessdata directory holding ara.traineddata, wherever the distro put it.
RUN mkdir -p /app/tessdata \
 && find /usr/share -name 'ara.traineddata' -exec cp -n {} /app/tessdata/ \; \
 && ls -l /app/tessdata \
 && test -s /app/tessdata/ara.traineddata

ENV FINAL_TESSDATA_DIR=/app/tessdata \
    FINAL_STORAGE_LOCAL_ROOT=/var/final-files \
    FINAL_ENGINE_DATA_DIR=/var/final-engine-data

RUN mkdir -p /var/final-files /var/final-engine-data

EXPOSE 8000
CMD ["sh", "/app/infra/entrypoint.sh"]
