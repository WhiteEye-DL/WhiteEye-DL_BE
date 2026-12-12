"""Swagger(OpenAPI) 설명 — 경로마다 분류 · 요약 · 응답 예시(docs/mock)를 붙인다.

서버를 띄우면 `/docs`(Swagger UI) · `/redoc` · `/openapi.json`에서 볼 수 있다.
저장소에 둔 `docs/openapi.json`은 `python -m whiteeye_be.openapi_docs`로 다시 만든다(테스트가 어긋나면 막음).
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

from fastapi import FastAPI
from fastapi.routing import APIRoute

API_VERSION = "3.7"
MOCK = Path(__file__).resolve().parents[1] / "docs" / "mock"
OPENAPI_FILE = Path(__file__).resolve().parents[1] / "docs" / "openapi.json"

DESCRIPTION = """\
WhiteEye 이상거래 모니터링 서비스 BE. 계약 원문은 `docs/API.md`, 응답 예시는 `docs/mock/`.

- 과거 거래 재생 시연입니다(실시간 탐지 아님). 시각은 시간대 없는 ISO 8601 시뮬레이션 시각.
- **정답(`true_label`) · 정답 패턴 그룹 ID는 어떤 응답에도 들어가지 않습니다.**
- 재생 상태는 WebSocket `/ws/replay`로 갱신됩니다(Swagger에는 안 나옴 — API.md 3장).
"""

TAGS = [
    {"name": "재생", "description": "날짜 불러오기 · 재생 · 멈춤 · 속도. 응답은 모두 Snapshot"},
    {"name": "검토 목록", "description": "하루 마감 뒤 확정 목록 K건과 목록 밖 규칙 경보"},
    {"name": "거래 근거", "description": "관련 거래 · 심사 사실 요약(CaseFacts, RAG 입력)"},
    {"name": "심사 의견 · 보고서", "description": "AI 심사 의견(검증 후)과 모의 의심거래 보고서 버전"},
    {"name": "담당자 의견", "description": "담당자 판단 기록과 이력"},
    {"name": "연구 결과", "description": "AI가 미리 계산한 metrics · case_comparison · manifest(읽기 전용, 연구 화면 S1 · S2 전용)"},
    {"name": "모델", "description": "모델 카드"},
    {"name": "운영", "description": "Prometheus 지표"},
]

# (메서드, 경로) → (분류, 요약, 설명, 응답 예시 mock 파일)
ROUTES: dict[tuple[str, str], tuple[str, str, str, str | None]] = {
    ("GET", "/api/days"): ("재생", "재생할 수 있는 날짜", "", "days.json"),
    ("POST", "/api/replay/load"): ("재생", "날짜 불러오기", "`start` 생략 시 00:00. 없는 날짜 404", "snapshot_playing.json"),
    ("POST", "/api/replay/play"): ("재생", "재생", "", "snapshot_playing.json"),
    ("POST", "/api/replay/pause"): ("재생", "멈춤", "", "snapshot_playing.json"),
    ("POST", "/api/replay/speed"): ("재생", "속도 바꾸기", "`minutes_per_sec`는 1 · 10 · 60 중 하나(아니면 422)", "snapshot_playing.json"),
    ("GET", "/api/replay/state"): ("재생", "지금 재생 상태", "", "snapshot_closed.json"),
    ("GET", "/api/days/{day}/queue"): ("검토 목록", "확정 목록 K건", "(가) 통합 위험 상위 K. 마감 전 409", "queue.json"),
    ("GET", "/api/days/{day}/rule-outside"): ("검토 목록", "목록 밖 규칙 경보", "마감 전 409", "rule_outside.json"),
    ("GET", "/api/transactions/{tx_id}/related"): ("거래 근거", "관련 거래(근거)", "없거나 아직 안 보이는 거래 404", "related.json"),
    ("GET", "/api/transactions/{tx_id}/case-facts"): ("거래 근거", "심사 사실 요약 CaseFacts", "공통 연동 명세 §2. 070 빌드면 `view_bank`가 붙음", "case_facts.json"),
    ("POST", "/api/transactions/{tx_id}/review-assist"): ("심사 의견 · 보고서", "AI 심사 의견 생성 · 검증", "template · stored. 숨긴 문장은 위치 · 오류 코드만. 생성 불가 503", "review_assist.json"),
    ("GET", "/api/transactions/{tx_id}/review-assist"): ("심사 의견 · 보고서", "가장 최근 AI 심사 의견", "없으면 404", "review_assist.json"),
    ("POST", "/api/reports"): ("심사 의견 · 보고서", "모의 보고서 1판 만들기", "지금 시야에 담당자 의견 없음 · 이미 보고서 있음 409", "report.json"),
    ("PUT", "/api/reports/{report_id}"): ("심사 의견 · 보고서", "보고서 수정(새 버전)", "`base_version` 필수(최신 아니면 409). 검토자는 작성자 · 의견 작성자가 아니어야 함(422). 다른 시야 보고서는 404", "report.json"),
    ("GET", "/api/reports/{report_id}/versions"): ("심사 의견 · 보고서", "보고서 모든 버전", "오래된 순. 지금 시야의 보고서만(다른 시야 404)", "report_versions.json"),
    ("GET", "/api/transactions/{tx_id}/report"): ("심사 의견 · 보고서", "거래의 최신 보고서", "지금 시야의 보고서만. 없으면 404", "report.json"),
    ("POST", "/api/reviews"): ("담당자 의견", "담당자 의견 저장", "다시 저장하면 새 행이 쌓임(덮어쓰지 않음)", None),
    ("GET", "/api/reviews"): ("담당자 의견", "그날 담당자 의견", "지금 시야(`view_bank`)에서 저장한 의견만", "reviews.json"),
    ("GET", "/api/reviews/{tx_id}/history"): ("담당자 의견", "거래의 의견 이력", "오래된 순. 지금 시야에서 저장한 의견만", "review_history.json"),
    ("GET", "/api/models"): ("모델", "모델 카드 목록", "", "models.json"),
    ("GET", "/api/research/runs"): ("연구 결과", "결과 묶음(manifest) 목록", "`WHITEEYE_RESEARCH_DIR`이 없으면 빈 목록. 조건은 모두 선택", "research_runs.json"),
    ("GET", "/api/research/metrics"): ("연구 결과", "지표 행(S1)", "`status = not_run`이면 지표 값이 null → 화면은 N/A", "research_metrics.json"),
    ("GET", "/api/research/case-comparison"): ("연구 결과", "같은 사례 비교 행(S2)", "`rank_global`은 C-ref에서만", "research_case_comparison.json"),
    ("GET", "/metrics"): ("운영", "Prometheus 지표", "Accept에 `application/openmetrics-text`가 있으면 OpenMetrics(exemplar 포함)", None),
}


def annotate(app: FastAPI) -> None:
    """create_app 끝에서 부른다. 표에 없는 경로가 생기면 바로 알 수 있게 오류를 낸다."""
    app.title = "WhiteEye BE"
    app.version = API_VERSION
    app.description = DESCRIPTION
    app.openapi_tags = TAGS
    for route in app.routes:
        if not isinstance(route, APIRoute):
            continue
        for method in route.methods:
            key = (method, route.path)
            if key not in ROUTES:
                raise RuntimeError(f"Swagger 설명 없음: {method} {route.path} — openapi_docs.ROUTES에 추가")
            tag, summary, description, mock = ROUTES[key]
            route.tags, route.summary = [tag], summary
            route.description = description or route.description
            if mock and (MOCK / mock).exists():  # 예시 파일이 없는 환경(이미지 등)에서도 앱은 뜬다
                example = json.loads((MOCK / mock).read_text(encoding="utf-8"))
                route.responses = {**route.responses, route.status_code or 200: {
                    "description": "성공 (예시: docs/mock/" + mock + ")",
                    "content": {"application/json": {"example": example}}}}


def dump() -> str:
    from .api import create_app
    from .bus import MemoryBus
    from .config import Settings
    app = create_app(Settings(), bus=MemoryBus(), start_ticker=False, start_consumers=False)
    return json.dumps(app.openapi(), ensure_ascii=False, indent=2) + "\n"


if __name__ == "__main__":
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else OPENAPI_FILE
    out.write_text(dump(), encoding="utf-8")
    print(f"{out} 저장")
