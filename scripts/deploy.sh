#!/usr/bin/env bash
# VM의 Compose 스택에 커밋 태그 이미지를 적용한다.
set -euo pipefail

tag="${1:-}"
if [[ ! "$tag" =~ ^sha-[a-f0-9]{7}$ ]]; then
  printf '사용법: %s sha-<커밋 7자리> [Compose 디렉터리]\n' "$0" >&2
  exit 2
fi

app_dir="${2:-}"
if [[ -z "$app_dir" ]]; then
  app_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
fi
cd -- "$app_dir"
exec 9< .
flock -n 9 || { printf '이미 이 Compose 디렉터리에서 배포 중입니다.\n' >&2; exit 1; }

image=ghcr.io/whiteeye-dl/whiteeye-be
health_url="${WHITEEYE_DEPLOY_HEALTH_URL:-http://127.0.0.1:8000/api/days}"
previous=
active_api=$(docker compose ps -q api)
if [[ -n "$active_api" ]]; then
  old_image=$(docker inspect --format '{{.Image}}' "$active_api")
  old_id="${old_image#sha256:}"
  previous="rollback-${old_id:0:12}"
  docker image tag "$old_image" "$image:$previous"
fi

healthy() {
  local deadline=$((SECONDS + 30)) remaining max_time
  while (( SECONDS < deadline )); do
    remaining=$((deadline - SECONDS))
    max_time=$((remaining < 3 ? remaining : 3))
    if [[ "$(curl --silent --max-time "$max_time" --output /dev/null --write-out '%{http_code}' "$health_url")" == "200" ]]; then
      return 0
    fi
    sleep 1
  done
  return 1
}

WHITEEYE_TAG="$tag" docker compose pull
if WHITEEYE_TAG="$tag" docker compose up -d --no-build && healthy; then
  printf '%s 배포 및 API 확인 완료\n' "$tag"
  exit 0
fi

printf '%s 배포 후 API 확인에 실패했습니다.\n' "$tag" >&2
if [[ -n "$previous" ]]; then
  if WHITEEYE_TAG="$previous" docker compose up -d --no-build && healthy; then
    printf '이전 이미지로 복구했습니다 (%s).\n' "$previous" >&2
  else
    printf '이전 이미지를 시작한 뒤에도 API 확인에 실패했습니다.\n' >&2
  fi
else
  docker compose stop api scorer audit
fi
exit 1
