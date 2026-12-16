#!/usr/bin/env bash
set -euo pipefail
mkdir -p reports
docker run --rm --network=host -v "$(pwd)/reports:/zap/wrk/:rw" \
  ghcr.io/zaproxy/zaproxy:stable zap-baseline.py \
  -t http://localhost:8000 -r zap_report.html || true
echo "OWASP ZAP baseline report written to reports/zap_report.html"
