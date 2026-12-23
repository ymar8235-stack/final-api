#!/usr/bin/env bash
# Traineddata for the Tesseract fallback path, from tessdata_best.
#
# ara (13MB): without it, scanned Arabic pages cannot be read at all. PaddleOCR
# is better on Arabic prose but is a ~700MB optional extra.
# eng (15MB): needed because the vendored ingest contract test OCRs an English
# fixture, and because an English textbook is a real case for this product.
#
# Both are gitignored: they are downloaded, not committed.
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p tessdata
for lang in ara eng; do
  if [ -f "tessdata/$lang.traineddata" ]; then
    echo "tessdata/$lang.traineddata already present"
    continue
  fi
  curl -sSL -o "tessdata/$lang.traineddata" \
    "https://raw.githubusercontent.com/tesseract-ocr/tessdata_best/main/$lang.traineddata"
  echo "fetched $lang: $(du -h "tessdata/$lang.traineddata" | cut -f1)"
done
