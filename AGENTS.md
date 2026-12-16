# AGENTS.md — 백엔드 협업 및 작업 안내

WhiteEye 팀의 백엔드 담당자와 작업을 이어받는 도구가 구현 기준, 진행 상황, 작업 방법을 확인하는 문서다.
**답변 · 보고 · 커밋 메시지 · PR 본문은 전부 한국어로.**

## 1. 무엇을 만드나

과거 거래(IBM AML 데이터)를 시간순으로 다시 흘려 보내며, 모델 위험도 상위 K건으로 **오늘 검토 목록**을 만들고
담당자가 관련 거래를 보고 의견을 남기는 서비스. **「실시간 탐지」라고 쓰지 말고 「과거 거래 재생 시연」이라고 쓴다.**

- 목록 방식 (가): 그날 위험도(`score`) 상위 K건(기본 500). 모의 규칙은 자리를 차지하지 않고 표시만. K 밖 규칙 경보는 「목록 밖 규칙 경보」 탭
- 재생 중엔 시각 t까지로 **잠정 목록**, 24:00 마감 때 **확정 목록**. 속도와 무관하게 확정 목록은 같다
- 관련 거래: 2단계 · ±24시간 · 상위 10건, **t 이후 거래는 절대 근거로 쓰지 않음**

## 1-1. 과거 거래 재생의 운영 검증

팀원 누구나 같은 환경에서 과거 거래를 재생하고, 지연과 결과 정합성을 확인하며, 장애 복구 절차를 재현할 수 있어야 한다.
**구현할 때는 [`docs/운영_설계.md`](docs/운영_설계.md)를 읽고 따른다.** 지표와 SLO 정의, 알림과 대시보드 쿼리, 대응 절차와 실험 기록 양식을 정리했다. 아래 항목은 측정값이나 검증 결과를 남기는 기준이다.

| 무엇 | 어떻게 보여 주나 | Task |
|---|---|---|
| 독립 소비와 기록 | scorer가 점수를 처리하고 audit이 경보를 보관하도록 같은 흐름을 **별도 소비 그룹**에서 읽는다 | 6b · 6c |
| 장애 시 결과 정합성 | 최소 한 번 전달, `tx_id` 중복 제거, 처리 완료 시각을 적용한다. 소비자 재시작 전후 확정 목록을 비교하고 `docs/postmortem_scorer.md`에 기록한다 | 6b · 6e |
| SLO 기반 운영 | 약속 3개: 신선도(10분 속도, 틱 99%가 지연 5초 이하) · 정합성(누락 · 중복 · 미래 근거 · 마감 불일치 늘 0) · 의견 저장(성공 99.9%, p95 300ms). 기간은 **재생 1회**(30일 SLO라고 쓰지 않음). burn rate 알림(1m/5m/30m) + 알림마다 `docs/runbook.md` | 6d |
| 거래 결과 대조 | `whiteeye_reconcile_missing/duplicate`, `whiteeye_future_leak_total`, `whiteeye_close_mismatch`로 기대한 거래와 실제 처리 결과를 비교한다 | 6d |
| 성능 비교 | 병목을 수정한 전후에 같은 조건으로 측정해 결과와 실험 조건을 `docs/운영기록.md`에 남긴다 | 6d |
| 준법감시 업무 지원 | Grafana에서 의견과 미검토 현황을 확인하고, Alertmanager에서 업무 알림과 운영 알림을 분리한다 | 6g |

(선택) 6i 분산 추적은 거래 단위가 아니라 **재생 1초 묶음(틱) 단위**로 span을 만든다(보내기 → scorer → 반영 → 화면 전송). 켰을 때 처리량 비용도 잰다.

## 2. 문서 위치 (먼저 읽을 것)

| 문서 | 위치 | 비고 |
|---|---|---|
| 서비스 구상 (spec, 최상위 기준) | `../../docs/서비스_구상_이상거래_모니터링.md` (v2.1) | git 밖 로컬 폴더. 통과 조건은 7-6 |
| 구현 계획 (Task 목록) | `../../docs/superpowers/plans/2026-12-08-monitoring-mvp.md` | git 밖. Task마다 파일 · 인터페이스 · 테스트가 있음 |
| 공통 개발 명세 (팀 기준) | [WhiteEye-DL.github.io `docs/common-spec` › spec/](https://github.com/WhiteEye-DL/WhiteEye-DL.github.io/tree/docs/common-spec/spec) | 연동 형식(CaseFacts · 심사 의견 · 보고서)은 INTERFACE_SPEC, 결정은 DECISIONS. Notion · Slack과 다르면 이 폴더를 따름 |
| API 계약 | `docs/API.md` (v3.12) · 응답 예시 `docs/mock/*.json` | FE와의 약속. 키를 바꾸면 변경 이력 버전 올리고 FE에 알림 |
| **운영 설계 (Kafka · Prometheus · Grafana)** | `docs/운영_설계.md` | 6b~6i 구현 기준. 저장소 안이라 어디서든 보임 |
| 진행 장부 | `.superpowers/sdd/2026-12-08-monitoring-mvp/progress.md` | git에서 제외됨(로컬만). 아래 4절에 요약을 옮겨 둠 |

`../../`로 시작하는 문서는 상위 프로젝트 폴더(`07_딥러닝 프로젝트`)에 있다. 로컬에 없으면 팀 공유 자료의 최신본을 확인한다.

## 3. 꼭 지킬 규칙

- **Kafka는 필수.** Kafka 없이 도는 운영 경로를 만들지 않는다(메모리 버스는 테스트 전용)
- 정답(`true_label`) · `split` · 패턴/그룹 ID는 서빙 파일 · API · Kafka 메시지 · FE 어디에도 넣지 않는다 (`contracts.FORBIDDEN_COLUMNS`)
- 키 · 비밀값(`SLACK_WEBHOOK_URL`, 배포 SSH 키, `RENDER_DEPLOY_HOOK` 등)은 커밋 금지 → GitHub secrets 또는 `.env`
- 원본 데이터 · 모델 파일 · `data/` · `*.sqlite`는 커밋 금지 (.gitignore에 있음)
- **슬랙 메시지는 초안만** 만든다. 직접 보내지 않는다. `#00-공지사항`에는 절대 안 씀
- **PR은 만들되 합치지(merge) 않는다.** 병합은 저장소 담당자가 검토 후 진행한다.
- 노션 문서에는 사람 이름 대신 역할 이름, 고치면 변경 이력 버전을 올린다
- 사용자 이메일 등 개인정보를 외부 요청에 넣지 않는다

## 4. 진행 상황 (2026-12-12 기준)

| Task | 내용 | PR | 상태 |
|---|---|---|---|
| 1 | 뼈대 · 데이터 약속 · 가짜 데이터 · 빌드 + CI 단위 테스트 | #4 | 합쳐짐 |
| 2 | 오늘 검토 목록 (가) | #5 | 합쳐짐 |
| 3 | 관련 거래 · 허브 · 묶음 | #6 | 합쳐짐 |
| 4 | 하루 마감 · 확정 목록 | #7 | 합쳐짐 |
| 5 | 재생 엔진 | #8 | 합쳐짐 |
| 6 | API · WebSocket · 의견 저장 | #9 | 합쳐짐 |
| 6b | Kafka 재생 통로 | #11 | 합쳐짐 |
| 6c | compose 한 줄 실행 · scorer/audit 분리 | #12 | 합쳐짐 |
| 6d | 관측 — SLO · 정합성 대조 · 운영 대시보드 · 개선 사례 | #14 | 합쳐짐 |
| 6e | 장애 복구 — scorer 중단 후 확정 목록과 감사 로그 비교 | #15 | 합쳐짐. [실험 회고](docs/postmortem_scorer.md) |
| 6f | CI — PR에서 단위 테스트와 Kafka 통합 테스트 실행 | #16 | 합쳐짐. 두 검사와 로그 업로드 통과 |
| 6g | 준법감시 대시보드 · 업무 알림 | #17 | 합쳐짐. 예시 대시보드와 검토 지표 확인 |
| 6h | CD — CI 성공 후 GHCR에 이미지 발행, 승인 후 배포 | #18 | 합쳐짐. [배포 문서](docs/배포.md) |
| 6i | 분산 추적 — 틱 하나 = 추적 하나(publish → score → apply → broadcast), mark 헤더 `traceparent`, Tempo · exemplar | #29 | 합쳐짐(12/12, 선택 과제). compose에서 4구간 확인, 추적 켬/끔 처리량 차이는 오차 안([운영기록](docs/운영기록.md)) |

12/9부터는 구현 계획 「현재 진행 순서」(팀장 제안)를 따른다. 위 Task 번호는 참고용.

| 순서 | 내용 | PR | 상태 |
|---|---|---|---|
| 1 | 9/7 LightGBM 샘플을 서빙 입력으로 변환 | #20 | 합쳐짐 |
| 2 | 서빙 빌드 병목 개선 · 하루치 검증 | #21 | 합쳐짐 |
| 3 | CaseFacts 생성 (`GET /api/transactions/{tx_id}/case-facts`) | #22 | 합쳐짐. 9/7 확정 목록 500건 대조(불일치 0) |
| 4 | 심사 기준 ⑤ · 경계 조건 반영 (API v3.0) | #26 | 합쳐짐(12/11). ④ USD 환산 · 자기 이체 제외 포함. 9/7 ④ 판단 불가 407/500(샘플이 하루치) |
| 5 | RAG 심사 의견 · 검증기 연결 (`review-assist`) | #25 | 합쳐짐. 검증기 사본은 AI main `b8f64cf`(12/14에 다시 받음), 9/7 500건 템플릿 전부 ready |
| 5 보완 | 검증에 법령 조각(`WHITEEYE_LAWS_PATH`) 연결 · `kb_version` 기록 | #27 | 합쳐짐(12/11). 시연 방식(검색 연동 · `stored`)은 양대천 결정 대기 |
| 6 | 모의 보고서 저장 · 수정 · 버전 API | #23 | 합쳐짐 |
| 6 보완 | 담당자 의견 작성자 `by` · 의견 작성자는 보고서 검토자 불가 | #28 | 합쳐짐(12/11). FE #14와 같은 규칙 |
| 방향 수정 1 | **070 은행 시야 고정 스냅샷 빌드** (`build --view-bank 070`, CaseFacts `view_bank`, ③ · ⑤ 판단 불가, API v3.3) | #30 | 합쳐짐(12/12). 12/11 방향 수정안 6절 · 12/12 양대천 승인. 9/7 샘플 확인은 [운영 기록](docs/운영기록.md) |
| 방향 수정 2 | 연구 결과 읽기 전용 API (`/api/research/runs` · `metrics` · `case-comparison`, `WHITEEYE_RESEARCH_DIR`) + Swagger 설명 · `docs/openapi.json` (API v3.4) | #31 | 합쳐짐(12/12). AI `exp/bank070-weekend` fixture 4세트 · 예비 결과 A · B1 통과. #30 병합 뒤 main과 맞춤 |
| 방향 수정 3 | #30 남은 일 — CaseFacts 근거 상한 50 · 은행 시야 건수 문장 · `stored` 은행 시야 폴더 `view-070/` (API v3.5) | #32 | 합쳐짐(12/12). 템플릿 시야 문장에 `070` · `③`은 검증기가 막아 xfail 유지 — AI 검증기 과제 |
| 방향 수정 4 | 모의 보고서를 은행 시야별로 저장 · 조회 (`reports.view_bank`, 은행 시야 ID `R-view-070-<case_id>`, API v3.6) | #33 | 합쳐짐(12/12) |
| 방향 수정 5 | 담당자 의견 · 마감 기록(준법감시 지표)을 은행 시야별로 저장 · 조회 (API v3.7) | #34 | 합쳐짐(12/12) |
| 시연 | 실제 데이터에서 audit 재시작 수정 · 발표 시연용 Compose([`docs/시연.md`](docs/시연.md)) | #35 · #36 | 합쳐짐(12/12). 화면 이미지는 FE #33. 070 예비 점수 + 모의 규칙 결과로 9/7 · 9/8 시연 빌드를 만들어 재생 확인(12/14). 딥러닝 점수 · `stored` 의견은 파일을 받은 뒤 확인 |
| 시연 | 070 은행 시야 시연 확인 문서 · 24:00 마감 때 API가 멈추던 문제 | #37 · #38 | 합쳐짐(12/13) |
| 시연 | 마감을 계산하는 동안 다음 날 00:00 거래가 근거에 보이던 문제(#38 리뷰) | #39 | 합쳐짐(12/14). 시연 서버에서 이틀 재생 확인 |
| 시연 | #38 리뷰 나머지 — 모델 카드와 빌드 시야가 다르면 멈춤 · 지난 날 거래는 그날 마감 기준 · 검증기 사본 AI `b8f64cf` (API v3.8) | #40 | 합쳐짐(12/14) |
| 시연 | #40 리뷰 제안 — 지난 날 거래의 관련 거래 응답에 그날 마감 목록의 순위 · 묶음(`anchor.rank` · `cluster_id`) | #41 | 합쳐짐(12/14) |
| 문서 | README API 계약 링크 v2.3.1 → v3.8 · FE 연결 상태 · `docs/시연.md` 070 이틀 빌드 절차 · 결과 | #42 | 합쳐짐(12/14) |
| 문서 | `docs/시연.md` 070 빌드를 실제로 되는 세 단계로(AI `exp/bank070-weekend` `make_be_input.py --model-name` → `prepare_model_sample` → build) | #43 | 합쳐짐(12/15) |
| 6 | 공개 체험 모드(`WHITEEYE_PUBLIC_DEMO`): 재생 조작은 발표자 키만, 의견 · 보고서 · 분석 의견은 방문자별 공간, 거절 수 지표 (API v3.9) | #44 | 합쳐짐(12/15) |
| 6 | 공개 모드에서 키 · 방문자 ID 없는 조회는 빈 공간(발표자 기록이 키 없이 안 읽힘) (API v3.10) | #46 | 합쳐짐(12/15) |
| 5 | 검증기 사본 갱신(AI #13 `view_bank` + #14 은행 번호 정확 비교, AI main `a7a9970`) — 「070 은행」 시야 문장을 막지 않음, C4 xfail 풂. 070 저장본 9/7 50건 ready 50 | #45 | 합쳐짐(12/16) |
| 6 | 정합성 지표에 거래 날짜(`day`) — 운영 상태 「날짜별 마감 점검」(FE #67)용 | #47 | 합쳐짐(12/16) |
| 6 | 공개 재생 방송(`/ws/replay`)의 목록 `review`를 비움 · 저장본이 없는 거래 503에 담당자 판단 · 보고서 작성 안내 (API v3.11) | #48 | 합쳐짐(12/16) |
| 6 | 연구 결과 파일에 메인 실험 조건 `scenario = pooled` · 평가 구간 9/9~18 허용(공통 명세 v0.6.2, 001 연구 결과 화면용) (API v3.12) | 이 PR | 리뷰 대기 |
| 7 | 화면 연동 | — | FE 디자인 개편은 main에 들어감. FE #14(김성진) 병합 뒤 심사·보고 화면 이식. 규칙 대조: FE 목업 · BE 가짜 데이터의 R-xx가 AI mock-v1과 다름(연동 PR에서 맞춤) |

계획과 다르게 정한 것(장부의 Ruling 요약):
- 목록 동점은 모델 `rank_in_day` 순 (tx_id 문자열 정렬 문제 회피)
- 은행 시야 빌드: 거래를 원본 은행 문자열(`from_bank` · `to_bank`)로 **가장 먼저** 거르고, USD 환율은 거르기 전 전체 거래로 정한다(070은 통화가 다른 거래가 없음). 점수는 남은 거래만 날짜마다 1부터 다시 매긴다(전체 순위면 3K 필터에 다 걸려 빈 목록). 서빙 폴더 `view.json`이 API CaseFacts `view_bank`로 이어진다
- 은행 시야 ③ · ⑤(D-F6): 보이는 근거로 충족 → true, 다른 은행 계좌에서 끊김 → null, 모두 070 계좌 → false. 판단 불가 이유 문장은 숫자 없이 써서 템플릿 의견 `missing_info`에도 남긴다
- 서빙 빌드는 송신·수신 계좌와 거래 시각을 한 번 색인해 심사 기준 ①~⑤를 계산한다(경계 조건은 `criteria.py` 머리말). 비교 결과는 [운영 기록](docs/운영기록.md)에 남긴다.
- 처리 건수(`processed`)는 분 단위 파일이 아니라 거래 시각으로 직접 셈 (분 단위는 t가 든 1분을 미리 셈)
- API 테스트는 `create_app(settings, start_ticker=False)` — 1초 틱이 테스트와 경쟁하지 않게. 틱 경로는 uvicorn을 직접 띄워 확인함
- 관련 거래 중 점수 파일에 없는 거래는 `score` · `rank`가 `null` (API.md v2.1)
- 6b: 엔진은 `step`(t 올리기) · `take_window`(보낼 창) · `apply`(받은 메시지)로 나뉨. 테스트는 `tests/pipeline.py`의 `Pump`로 메모리 통로를 동기로 비움. 메시지마다 `load`(재생 load마다 새 값)를 넣어 이전 재생의 늦은 메시지를 버림
- 6c: compose의 `fe` 서비스는 FE가 API를 읽게 되는 Task 7에서 붙임(지금 FE는 시안). 가짜 데이터는 `prep` 컨테이너가 만들고, compose의 K 기본값은 20(실제 데이터는 `WHITEEYE_K=500`)
- 6c: KafkaBus는 그룹이 있으면 자동 커밋을 끄고, mark 처리 뒤 flush → commit (최소 한 번 전달). scorer · audit 상태 확인은 심장 박동 파일(`whiteeye_be/health.py`)
- 6d: 처리 지연 = 아직 mark가 안 돌아온 가장 오래된 창을 보낸 뒤 흐른 실제 초, **1초 틱마다** 관측(scorer가 멈춰도 지연이 보이게 — 6e 장애 시험의 근거). 정합성은 audit가 따로 대조(:9101), 미래 근거는 API가 응답 직전에 걸러 내며 셈, 마감 불일치는 마감 때 `close_queue` 파일과 비교
- 6d: 대시보드 JSON은 손으로 고치지 말고 `scripts/make_ops_dashboard.py`를 고쳐 다시 생성
- 6d 개선 사례 1(`docs/운영기록.md`): producer `max_batch_size` 16KB → 1MB로 하루 10만 건 · 1시간 속도에서 신선도 64% → 100%, 지연 최대 7.0초 → 0.0초. 측정 도구 `scripts/bench_pipeline.py`
- 6b 측정(가짜 데이터, 1시간 속도): 틱당 약 121건 보내기 평균 74ms · 최대 143ms → 메시지 한 건씩 `await send`라 실제 데이터(틱당 약 1.8만 건)에서는 느릴 것. **6d 개선 사례 후보**(보내기를 묶어서)
- 배포 대상 미정. CD는 `main`의 CI 성공 후 GHCR 이미지를 발행한다. `DEPLOY_TARGET`이 비어 있으면 이미지 발행까지만 실행한다. VM과 Render 설정은 [배포 문서](docs/배포.md) 참고.

## 5. 작업 방법

```bash
python -m venv .venv && .venv/Scripts/pip install -r requirements.txt     # Windows. macOS·Linux는 .venv/bin/
docker compose up -d --wait kafka                                          # Kafka (Docker Desktop 필요)
.venv/Scripts/pytest -q                                                    # 단위 79개, Kafka 통합 4개. Kafka가 꺼져 있으면 통합 테스트를 건너뜀
bash scripts/check_rules.sh                                                # Prometheus 규칙 문법 + 알림 단위 테스트 (promtool, Docker)
.venv/Scripts/python -m whiteeye_be.fake_data --out data/fake_inputs --seed 7
WHITEEYE_K=20 .venv/Scripts/python -m whiteeye_be.build --inputs data/fake_inputs --out data/serve
WHITEEYE_K=20 WHITEEYE_DATA_DIR=data/serve .venv/Scripts/uvicorn whiteeye_be.api:app --port 8000
```

Task 하나를 이렇게 한다:
1. 계획에서 그 Task 부분만 읽는다 (파일 · 인터페이스 · 테스트 이름 · 기대 결과)
2. **실패하는 테스트 먼저** 쓰고 실패를 확인 → 구현 → 전체 `pytest -q` 통과
3. 계획과 다르게 하면 장부에 `Task N: Ruling: 무엇을 — 왜 — 틀리면 비용` 한 줄
4. 브랜치 `feat/mvp-<이름>`에 커밋 → 푸시 → PR
   - 제목은 `[종류/작성자] 변경 내용` 형식을 사용하고, 본문은 `.github/pull_request_template.md`를 따른다.
   - 앞 PR이 아직 안 합쳐졌으면 그 브랜치 위에 쌓고 본문에 「#N을 먼저 합쳐 주세요」
5. 장부에 `Task N: complete (commits a..b, tests: … → N passed)`

코드 구조 (`whiteeye_be/`): `config` 설정 · `contracts` 칸 이름/파일 로드 · `fake_data` 가짜 입력 · `build` 서빙 파일 5개 ·
`queue` 목록 계산 · `related` 관련 거래/허브/묶음 · `close` 하루 마감 · `replay` 재생 엔진 · `reviews` 의견 SQLite · `api` FastAPI

## 6. 팀 작업에 필요한 설정과 검토

- 로컬 시연을 실행하는 사람은 Docker를 준비한다.
- 외부 배포나 알림 연결이 필요하면 팀이 배포 대상과 알림 채널을 정한다. 저장소 관리자가 필요한 Secrets와 Slack 웹훅을 설정한다.
- 팀 공유 메시지는 초안을 검토한 후 채널 담당자가 게시한다. GitHub 알림 구독은 `#08` 채널에서 관리한다.
- 저장소 담당자는 검토가 끝난 PR을 병합한다.
