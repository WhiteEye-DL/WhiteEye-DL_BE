# AGENTS.md — 이 저장소를 이어받는 AI(코덱스 · Claude)에게

담당자: 이성진 (풀스택 · 운영). 이 문서만 읽고 바로 다음 Task를 이어서 할 수 있게 쓴다.
**답변 · 보고 · 커밋 메시지 · PR 본문은 전부 한국어로.**

## 1. 무엇을 만드나

과거 거래(IBM AML 데이터)를 시간순으로 다시 흘려 보내며, 모델 위험도 상위 K건으로 **오늘 검토 목록**을 만들고
담당자가 관련 거래를 보고 의견을 남기는 서비스. **「실시간 탐지」라고 쓰지 말고 「과거 거래 재생 시연」이라고 쓴다.**

- 목록 방식 (가): 그날 위험도(`score`) 상위 K건(기본 500). 모의 규칙은 자리를 차지하지 않고 표시만. K 밖 규칙 경보는 「목록 밖 규칙 경보」 탭
- 재생 중엔 시각 t까지로 **잠정 목록**, 24:00 마감 때 **확정 목록**. 속도와 무관하게 확정 목록은 같다
- 관련 거래: 2단계 · ±24시간 · 상위 10건, **t 이후 거래는 절대 근거로 쓰지 않음**

## 1-1. Kafka · Prometheus · Grafana를 쓰는 이유 (DevOps 포트폴리오)

목표는 「Kafka · Prometheus · Grafana를 **썼다**」가 아니라 「**운영했다**」를 보여 주는 것이다.
**구현할 때는 [`docs/운영_설계.md`](docs/운영_설계.md)를 처음부터 끝까지 읽고 그대로 따른다.** 서비스 구상 7-7 · 계획 Task 6b~6i 원문 + 지표 정의(종류 · 라벨 · 버킷) · SLO PromQL · burn rate 알림 · 대시보드 패널 쿼리 · runbook/회고/운영기록 틀 · 하지 말 것이 다 들어 있다. 아래 표는 목차다.
도구를 띄우고 기본 대시보드를 붙이는 것으로 끝내지 않는다. 아래 여섯 가지가 각각 숫자나 문서로 남아야 한다.

| 무엇 | 어떻게 보여 주나 | Task |
|---|---|---|
| Kafka를 쓴 이유 | scorer(점수 붙이기)와 audit(경보 기록 보관, 특금법 기록 보관과 연결)가 같은 흐름을 **소비 그룹 두 개**로 각자 읽음 | 6b · 6c |
| 결과 보장 | 최소 한 번 전달 + tx_id 중복 제거 + watermark(화면은 min(t, watermark)까지만) → 소비자를 죽였다 살려도 **확정 목록이 같음** + 장애 회고 `docs/postmortem_scorer.md` | 6b · 6e |
| SLO 기반 운영 | 약속 3개: 신선도(10분 속도, 틱 99%가 지연 5초 이하) · 정합성(누락 · 중복 · 미래 근거 · 마감 불일치 늘 0) · 의견 저장(성공 99.9%, p95 300ms). 기간은 **재생 1회**(30일 SLO라고 쓰지 않음). burn rate 알림(1m/5m/30m) + 알림마다 `docs/runbook.md` | 6d |
| 결과가 맞는지 관측 (가장 큰 차별점) | 인프라 상태가 아니라 보낸 · 받은 · 기대한 거래를 대조하는 지표 `whiteeye_reconcile_missing/duplicate` · `whiteeye_future_leak_total` · `whiteeye_close_mismatch` | 6d |
| 개선 사례 하나 | 기준선 → 병목 특정 → 한 가지 수정 → 다시 측정, 전후 숫자와 실험 조건을 `docs/운영기록.md`에 | 6d |
| 운영 도구를 업무에 | Grafana 「준법감시」 대시보드(담당자 의견이 쌓여 추출기준 점검 자료가 됨) + Alertmanager → 슬랙 업무 알림 · 운영 알림 분리 | 6g |

(선택) 6i 분산 추적은 거래 단위가 아니라 **재생 1초 묶음(틱) 단위**로 span을 만든다(보내기 → scorer → 반영 → 화면 전송). 켰을 때 처리량 비용도 잰다.

## 2. 문서 위치 (먼저 읽을 것)

| 문서 | 위치 | 비고 |
|---|---|---|
| 서비스 구상 (spec, 최상위 기준) | `../../docs/서비스_구상_이상거래_모니터링.md` (v2.1) | git 밖 로컬 폴더. 통과 조건은 7-6 |
| 구현 계획 (Task 목록) | `../../docs/superpowers/plans/2026-12-08-monitoring-mvp.md` | git 밖. Task마다 파일 · 인터페이스 · 테스트가 있음 |
| API 계약 | `docs/API.md` (v2.1) · 응답 예시 `docs/mock/*.json` | FE와의 약속. 키를 바꾸면 변경 이력 버전 올리고 FE에 알림 |
| **운영 설계 (Kafka · Prometheus · Grafana)** | `docs/운영_설계.md` | 6b~6i 구현 기준. 저장소 안이라 어디서든 보임 |
| 진행 장부 | `.superpowers/sdd/2026-12-08-monitoring-mvp/progress.md` | git에서 제외됨(로컬만). 아래 4절에 요약을 옮겨 둠 |

`../../`는 이 저장소의 상위 프로젝트 폴더(`07_딥러닝 프로젝트`). 다른 컴퓨터라 없으면 이성진에게 받는다.

## 3. 꼭 지킬 규칙

- **Kafka는 필수.** Kafka 없이 도는 운영 경로를 만들지 않는다(메모리 버스는 테스트 전용)
- 정답(`true_label`) · `split` · 패턴/그룹 ID는 서빙 파일 · API · Kafka 메시지 · FE 어디에도 넣지 않는다 (`contracts.FORBIDDEN_COLUMNS`)
- 키 · 비밀값(`SLACK_WEBHOOK_URL`, 배포 SSH 키, `RENDER_DEPLOY_HOOK` 등)은 커밋 금지 → GitHub secrets 또는 `.env`
- 원본 데이터 · 모델 파일 · `data/` · `*.sqlite`는 커밋 금지 (.gitignore에 있음)
- **슬랙 메시지는 초안만** 만든다. 직접 보내지 않는다. `#00-공지사항`에는 절대 안 씀
- **PR은 만들되 합치지(merge) 않는다.** 합치는 건 이성진
- 노션 문서에는 사람 이름 대신 역할 이름, 고치면 변경 이력 버전을 올린다
- 사용자 이메일 등 개인정보를 외부 요청에 넣지 않는다

## 4. 진행 상황 (2026-12-09 기준)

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
| 6h | CD — CI 성공 후 GHCR에 이미지 발행, 승인 후 배포 | — | 검토 준비. [배포 문서](docs/배포.md) |
| 6i, 7~10 | (추적) · FE · 확인 | — | 계획에 있음 |

계획과 다르게 정한 것(장부의 Ruling 요약):
- 목록 동점은 모델 `rank_in_day` 순 (tx_id 문자열 정렬 문제 회피)
- `criteria_for`(규칙 근거 번호)는 행마다 전체를 훑어 느림 → **실제 데이터로 바꾸기(Task 11) 전에 계좌별 색인으로 최적화 필요**
- 처리 건수(`processed`)는 분 단위 파일이 아니라 거래 시각으로 직접 셈 (분 단위는 t가 든 1분을 미리 셈)
- API 테스트는 `create_app(settings, start_ticker=False)` — 1초 틱이 테스트와 경쟁하지 않게. 틱 경로는 uvicorn을 직접 띄워 확인함
- 관련 거래 중 점수 파일에 없는 거래는 `score` · `rank`가 `null` (API.md v2.1)
- 6b: 엔진은 `step`(t 올리기) · `take_window`(보낼 창) · `apply`(받은 메시지)로 나뉨. 테스트는 `tests/pipeline.py`의 `Pump`로 메모리 통로를 동기로 비움. 메시지마다 `load`(재생 load마다 새 값)를 넣어 이전 재생의 늦은 메시지를 버림
- 6c: compose의 `fe` 서비스는 FE가 API를 읽게 되는 Task 7에서 붙임(지금 FE는 시안). 가짜 데이터는 `prep` 컨테이너가 만들고, compose의 K 기본값은 20(실제 데이터는 `WHITEEYE_K=500`)
- 6c: KafkaBus는 그룹이 있으면 자동 커밋을 끄고, mark 처리 뒤 flush → commit (최소 한 번 전달). scorer · audit 상태 확인은 심장 박동 파일(`whiteeye_be/health.py`)
- 6d: 처리 지연 = 아직 mark가 안 돌아온 가장 오래된 창을 보낸 뒤 흐른 실제 초, **1초 틱마다** 관측(scorer가 멈춰도 지연이 보이게 — 6e 장애 시험의 근거). 정합성은 audit가 따로 대조(:9101), 미래 근거는 API가 응답 직전에 걸러 내며 셈, 마감 불일치는 마감 때 `close_queue` 파일과 비교
- 6d: 대시보드 JSON은 손으로 고치지 말고 `scripts/make_ops_dashboard.py`를 고쳐 다시 생성
- 6d 개선 사례 1(`docs/운영기록.md`): producer `max_batch_size` 16KB → 1MB로 하루 10만 건 · 1시간 속도에서 신선도 64% → 100%, 지연 최대 7.0초 → 0.0초. 측정 도구 `scripts/bench_pipeline.py`
- **빌드가 하루 10만 건에서 9분 넘게 안 끝남**(`criteria_for`) — 실제 데이터 전에 반드시 고칠 것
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
   - 제목 `[feat/seongjin] <한 일>`, 본문은 `.github/pull_request_template.md` 틀(무엇을·왜 / 어떻게 확인했나 / 알려진 한계 / 관련 / 체크)
   - 앞 PR이 아직 안 합쳐졌으면 그 브랜치 위에 쌓고 본문에 「#N을 먼저 합쳐 주세요」
5. 장부에 `Task N: complete (commits a..b, tests: … → N passed)`

코드 구조 (`whiteeye_be/`): `config` 설정 · `contracts` 칸 이름/파일 로드 · `fake_data` 가짜 입력 · `build` 서빙 파일 5개 ·
`queue` 목록 계산 · `related` 관련 거래/허브/묶음 · `close` 하루 마감 · `replay` 재생 엔진 · `reviews` 의견 SQLite · `api` FastAPI

## 6. 사용자가 해야 하는 일 (대신 하지 말 것)

- Docker Desktop 켜기 (6b부터 필요)
- 배포 대상 결정, Slack 웹훅 만들어 GitHub secrets에 넣기
- 슬랙 초안 보내기, `#08` 채널 `/github subscribe`
- PR 합치기
