#!/usr/bin/env bash
# AI 저장소 검증기(src/whiteeye/review)를 whiteeye_be/vendor/review_validator로 다시 받는다.
# 사용: bash scripts/sync_review_validator.sh <커밋 또는 브랜치>   (gh 로그인 필요)
set -euo pipefail
REF="${1:?커밋 또는 브랜치를 주세요}"
REPO=WhiteEye-DL/WhiteEye-DL_AI
DEST="$(dirname "$0")/../whiteeye_be/vendor/review_validator"
SHA=$(gh api "repos/$REPO/commits/$REF" --jq .sha)
for f in __init__ kb_laws kb_registry schema validate report report_eval; do
  gh api "repos/$REPO/contents/src/whiteeye/review/$f.py?ref=$SHA" -H "Accept: application/vnd.github.raw" > "$DEST/$f.py"
done
sed -i "s/^- 커밋: .*/- 커밋: \`$SHA\`/" "$DEST/SOURCE.md"
echo "받음: $SHA — SOURCE.md 해시 표를 다시 만들고 pytest로 확인하세요"
