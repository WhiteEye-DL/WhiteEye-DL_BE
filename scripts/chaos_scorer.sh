#!/usr/bin/env bash
# 재생 시연 중 scorer만 중단하고 같은 Compose 프로젝트에서 다시 시작한다.
set -euo pipefail
cd "$(dirname "$0")/.."

duration="${1:-10}"
if (( $# > 0 )); then shift; fi
if [[ ! "$duration" =~ ^[1-9][0-9]*$ ]]; then
  printf '사용법: %s [중단 초] [Docker Compose 옵션...]\n' "$0" >&2
  exit 2
fi
compose=(docker compose "$@")
grafana_url="${GRAFANA_URL:-http://localhost:3000}"
headers=(-H 'Content-Type: application/json')
if [[ -n "${GRAFANA_API_TOKEN:-}" ]]; then
  headers+=(-H "Authorization: Bearer $GRAFANA_API_TOKEN")
fi

annotate() {
  local action="$1"
  if ! curl --fail --silent --show-error --connect-timeout 3 --max-time 5 \
    "${headers[@]}" \
    --data "{\"dashboardUID\":\"whiteeye-ops\",\"tags\":[\"chaos\",\"scorer\"],\"text\":\"chaos: scorer $action\"}" \
    "${grafana_url%/}/api/annotations" > /dev/null; then
    printf 'Grafana에 scorer %s 표시를 기록하지 못했습니다.\n' "$action" >&2
  fi
}

restart_needed=false
restore_scorer() {
  if [[ "$restart_needed" == true ]]; then
    "${compose[@]}" start scorer || return
    restart_needed=false
    annotate start
  fi
}

if ! "${compose[@]}" ps --status running --services scorer | grep -Fxq scorer; then
  printf '지정된 Compose 프로젝트에서 scorer가 실행 중이어야 합니다.\n' >&2
  exit 1
fi

trap restore_scorer EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
annotate kill
restart_needed=true
"${compose[@]}" kill scorer
sleep "$duration"
restore_scorer
