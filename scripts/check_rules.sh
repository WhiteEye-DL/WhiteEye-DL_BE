#!/usr/bin/env bash
# Prometheus 규칙 문법 검사 + 알림 단위 테스트 (promtool은 prom/prometheus 이미지 안에 있음)
set -euo pipefail
cd "$(dirname "$0")/.."
export MSYS_NO_PATHCONV=1
IMG=prom/prometheus:v3.16.0
docker run --rm -v "$PWD/ops:/ops" --entrypoint promtool "$IMG" check config /ops/prometheus.yml
docker run --rm -v "$PWD/ops:/ops" -w /ops/rules --entrypoint promtool "$IMG" test rules slo_test.yml
