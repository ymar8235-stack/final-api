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
# No browser. Headless Chrome peaked at 1.7 GB rendering a three-page booklet,
# which cannot run in this container; WeasyPrint does the same job through
# Pango and HarfBuzz at a fraction of that. These are the libraries WeasyPrint
# needs, and the Arabic fonts it shapes with.
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      tesseract-ocr tesseract-ocr-ara tesseract-ocr-eng \
      libglib2.0-0 libgomp1 \
      libpango-1.0-0 libpangoft2-1.0-0 libharfbuzz0b libharfbuzz-subset0 \
      libfontconfig1 libfreetype6 libfribidi0 libthai0 libffi8 \
      libcairo2 libgdk-pixbuf-2.0-0 fonts-dejavu-core \
 && rm -rf /var/lib/apt/lists/*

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
