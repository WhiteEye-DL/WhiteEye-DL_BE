<div align="center">

# ⚙️ WhiteEye-DL_BE

**과거 거래 재생 · 오늘 검토 목록 · 근거 · 분석 의견 · 모의 보고서 API · 관측**

![기간](https://img.shields.io/badge/%EA%B8%B0%EA%B0%84-2026.12.08%20~%2012.18-0A0A0A?style=flat-square) ![역할](https://img.shields.io/badge/%EB%8B%B4%EB%8B%B9-%EC%84%9C%EB%B9%84%EC%8A%A4-FF5A4E?style=flat-square) ![branch](https://img.shields.io/badge/PR-main%20%E2%86%90%20feat%2F-6B6B6B?style=flat-square)

![Python](https://img.shields.io/badge/Python-3776AB?style=flat-square&logo=python&logoColor=white) ![FastAPI](https://img.shields.io/badge/FastAPI-009688?style=flat-square&logo=fastapi&logoColor=white) ![Kafka](https://img.shields.io/badge/Kafka-231F20?style=flat-square&logo=apachekafka&logoColor=white)

[![CI](https://github.com/WhiteEye-DL/WhiteEye-DL_BE/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/WhiteEye-DL/WhiteEye-DL_BE/actions/workflows/ci.yml)

[서비스 화면](https://whiteeye-six.vercel.app/) · [프로젝트 안내](https://whiteeye-dl.github.io/) · [조직](https://github.com/WhiteEye-DL) · [AI](https://github.com/WhiteEye-DL/WhiteEye-DL_AI) · [FE](https://github.com/WhiteEye-DL/WhiteEye-DL_FE)

</div>

---

AI 저장소에서 미리 계산한 **거래별 위험점수**로 **오늘 검토 목록(상위 K건)**, **관련 거래 · 거래 사실(근거)**, **법령 RAG 분석 의견**, **담당자 의견**, **모의 의심거래 보고서**를 내려주는 백엔드예요.

> ✅ **프로젝트 종료(2026-12-18)** — 최종 시연은 001 은행 2022-09-09 하루(거래 11,384건 → 검토 목록 500건, GINe+GAN 점수)였어요. 재생 누락 · 중복 · 다음 날 거래 0건, 분석 의견 저장본 20/20 검증 통과. 실행법과 확인한 값은 [`docs/시연.md`](docs/시연.md). 테스트 259개(main 4d8a010).

> ⚠️ 위험점수는 **검토 우선순위용**이에요. 범죄 확률이나 확정 판정이 아니고, 최종 판단은 담당자가 합니다.

## 🏗️ 구조

**과거 거래 재생 시연**을 위해 과거 거래를 시간순으로 흘려보내고 사전에 계산한 모델 점수 파일을 읽어요. 기본 Compose 실행은 예시 거래와 점수로 시작해요.

```mermaid
flowchart LR
  INPUT["거래 · 모델 점수 · 모의 규칙"] -->|build| SV[("서빙 파일")]
  SV --> RE["재생 엔진"]
  SV --> SCORER["scorer"]
  RE --> TX["Kafka transactions"]
  TX --> SCORER --> ALERTS["Kafka alerts"]
  ALERTS --> API["FastAPI REST · WebSocket"]
  ALERTS --> AUDIT["audit"] --> LOG[("경보 기록 SQLite")]
  API --> REVIEWS[("담당자 의견 SQLite")]
  API --> FE["React 화면"]
```

- **오늘 검토 목록**: 그날 거래 중 모델 위험도 상위 K건(기본 500). 모의 규칙은 목록 자리를 차지하지 않고 거래 옆에 표시만 해요. 규칙에 걸렸지만 K 밖인 거래는 「목록 밖 규칙 경보」로 따로 보여요.
- 재생 중에는 그 시각까지 처리된 거래로 **잠정 목록**, 24:00 마감 때 **확정 목록**을 만들어요. 재생 속도와 상관없이 확정 목록은 같아요.
- 거래를 열면 **그 시각까지의** 관련 거래(2단계 · ±24시간, 상위 10건)만 보여 줘요. 미래 거래는 근거로 쓰지 않아요.
- 재생은 **Kafka를 거쳐요**: 재생 시계가 움직일 때마다 그 사이 거래와 시각 표지(mark)를 `transactions`로 보내고, scorer가 점수 있는 거래만 `alerts`로 넘기고, 서버는 **받은 경보만으로** 목록을 만들어요. 화면은 받은 시각 표지(watermark)까지만 써서, Kafka가 늦어도 미래 거래가 보이지 않아요. 같은 거래가 두 번 와도 한 번만 세요.
- Prometheus·Grafana에서 처리 지연과 정합성 지표를 확인해요. scorer를 중단하고 재시작한 결과는 [장애 복구 회고](docs/postmortem_scorer.md)에 기록했어요. PR마다 단위 테스트와 실제 Kafka 통합 테스트를 실행해요. [운영 설계](docs/운영_설계.md)

## 🔌 API

**FE 연동 기준은 [`docs/API.md` v3.12](docs/API.md)**과 [`docs/mock/`의 응답 예시](docs/mock/)예요. FE 6개 화면이 이 API에 연결돼 있고, BE가 없으면 화면이 시연 데이터로 돌면서 「시연 데이터」로 표시해요. 실행 중인 서버의 `/docs`(Swagger)에서도 경로와 응답 예시를 볼 수 있어요.

| 메서드 · 경로 | 하는 일 |
|---|---|
| `GET /api/days` | 재생할 수 있는 날짜 |
| `POST /api/replay/load` · `play` · `pause` · `speed` | 재생 조작 (속도: 1초 = 1 · 10 · 60분) |
| `GET /api/replay/state` · `WS /ws/replay` | 재생 상태(스냅숏). WebSocket은 접속하자마자 한 번, 그 뒤 1초마다 |
| `GET /api/days/{day}/queue` · `/rule-outside` | 확정 목록 · 목록 밖 규칙 경보 (마감 전 409) |
| `GET /api/transactions/{tx_id}/related` | 관련 거래(근거). 아직 안 보이는 거래면 404 |
| `POST /api/reviews` · `GET /api/reviews?day=` · `GET /api/reviews/{tx_id}/history` | 담당자 의견 저장 · 목록 · 이력 |
| `GET /api/models` | 모델 카드 |
| `GET /api/transactions/{tx_id}/case-facts` | 심사 사실 묶음(CaseFacts) |
| `GET` · `POST /api/transactions/{tx_id}/review-assist` | 분석 의견 초안(템플릿 · 저장본). 검증을 통과한 문장만, 막힌 문장은 위치와 오류 코드만 |
| `POST /api/reports` · `PUT /api/reports/{id}` · `GET …/versions` | 모의 보고서 초안 · 수정(새 버전) · 버전 목록 |
| `GET /api/research/runs` · `/metrics` · `/case-comparison` | 연구 결과 파일 읽기 전용(실행 목록 · 지표 · 사례 비교, 평가 구간 9/9~18 `pooled`) |
| `GET /api/transactions/{tx_id}/report` | 지금 은행 시야로 만든 그 거래 보고서의 최신 버전 |

- 담당자 의견: `priority_report`(우선 보고 검토) · `investigate`(추가 조사) · `exclude`(제외). **사유는 꼭 적어야 해요.**
- 위험 점수는 검토 우선순위용이에요. 확정 판정이 아니에요.
- 보고서 작성자 · 검토자는 **인증 없이 이름만** 받아요(시연 범위). 실제 업무라면 로그인 사용자로 바꿔야 해요.

## ▶️ 실행

**Docker Compose로 실행** — Kafka · scorer · audit · API가 뜨고, 서빙 파일이 없으면 예시 데이터를 만들어 실행해요.

```bash
docker compose pull --ignore-buildable
docker compose build prep                    # 로컬 소스로 공유 백엔드 이미지 빌드
docker compose up -d --no-build --pull never # http://localhost:8000/api/days
docker compose ps                # Kafka · scorer · audit · API 상태 확인
docker compose down              # 데이터 볼륨을 유지한 채 끄기
```

| 서비스 | 하는 일 |
|---|---|
| `kafka` | 메시지 통로 (KRaft 단일 노드) |
| `scorer` | 소비 그룹 `whiteeye-scorer` — transactions → 점수 있는 거래만 alerts |
| `audit` | 소비 그룹 `whiteeye-audit` — alerts를 따로 읽어 `alert_log`(SQLite)에 기록 보관 |
| `api` | FastAPI · WebSocket. alerts를 받아 목록을 만듦 · `/metrics` |
| `prometheus` · `grafana` · `kafka-exporter` | 관측. Grafana http://localhost:3000 「WhiteEye 운영」(로그인 없이 보기), Prometheus :9090 |

관측 설계 · SLO · 알림은 [`docs/운영_설계.md`](docs/운영_설계.md), 알림 대응은 [`docs/runbook.md`](docs/runbook.md), 측정 · 개선 기록은 [`docs/운영기록.md`](docs/운영기록.md).

`prep`은 서빙 파일이 없을 때 한 번 실행돼요. `WHITEEYE_K`를 지정하지 않으면 기본 Compose는 하루 20건으로 실행해요. `.env.example`을 `.env`로 복사하면 파일에 설정된 500건을 사용해요. Compose는 틱 단위 분산 추적(`WHITEEYE_TRACING`, Task 6i)을 켜 둬요.

**발표 시연(화면 · 실제 데이터 포함)** 은 [`docs/시연.md`](docs/시연.md)를 따라 실행해요.

**로컬에서 개발할 때**

```bash
python -m venv .venv
```

가상 환경은 PowerShell에서 `.\.venv\Scripts\Activate.ps1`, macOS·Linux에서 `source .venv/bin/activate`로 활성화해요.

```bash
python -m pip install -r requirements.txt
python -m whiteeye_be.fake_data --out data/fake_inputs --seed 7
python -m whiteeye_be.build --inputs data/fake_inputs --out data/serve
docker compose up -d --wait kafka
```

로컬 API에서 scorer도 함께 실행하려면 PowerShell에서 `$env:WHITEEYE_SCORER_IN_APP = '1'`, macOS·Linux에서 `export WHITEEYE_SCORER_IN_APP=1`을 설정한 뒤 서버를 시작해요.

```bash
python -m uvicorn whiteeye_be.api:app --port 8000
```

테스트는 별도 터미널에서 가상 환경을 활성화한 뒤 `python -m pytest -q`로 실행해요. Kafka가 켜져 있으면 통합 테스트도 실행돼요. 다른 브로커 주소를 사용하거나 연결 실패를 검사 실패로 처리하려면 `WHITEEYE_TEST_KAFKA`를 설정하고 `python -m pytest -q -m kafka`를 실행해요.

## 🗄️ 데이터

| 파일 | 칸 | 만드는 곳 |
|---|---|---|
| `scores_<model_run_id>.parquet` | `tx_id · day · score(raw) · rank_in_day · model_run_id` | AI |
| `rule_hits_v<번호>.parquet` | `tx_id · rule_id · reason_text` | 기준모델 · 평가 |
| 원본 거래 | `tx_id · timestamp · sender · receiver · amount_paid · payment_currency · amount_received · receiving_currency · payment_format` | 데이터 |
| 서빙 파일 5개 | `transactions · scores · rule_hits · close_queue · minute_counts` | 이 저장소 `build` |

> 정답(`true_label`)과 정답 패턴 그룹 ID는 서빙 파일 · API 어디에도 넣지 않아요. 빌드가 버려요.

버전이 붙은 전달 파일을 빌드에 사용할 때는 `--inputs` 폴더에 거래를 `raw.parquet`, 점수를 `scores.parquet`, 모의 규칙 결과를 `rule_hits.parquet` 이름으로 배치해요. `--out` 폴더에는 위 표의 서빙 파일이 생성돼요.

### 9월 7일 LightGBM 예비 점수 샘플 (12/12 연동 검증용 · 최종 시연 아님)

팀 공통 데이터의 `service_sample_val0907` 폴더를 로컬에 받은 뒤 서빙 빌드 입력으로 변환해요.

```bash
python -m whiteeye_be.prepare_model_sample --source data/service_sample_val0907 --out data/model_sample_inputs
```

변환기는 원본 계좌 필드를 `은행:계좌`로 구성하고 모델의 raw 점수와 순위를 보존해요. 빌드는 샘플이 제공한 USD 환산액을 사용해요. 전체 입력의 거래와 점수는 각각 482,751건이며 ID가 모두 일치해요. 2,048건으로 수행한 서빙 빌드에서 패키지의 상위 500건과 확정 목록의 ID 및 순서가 일치했어요.

> 이 확인은 **서비스 연동 검증**이에요(점수가 깨지지 않고 순서대로 서빙된다는 뜻). 이 점수는 이전 분할(9/1~9/6 학습)로 만든 무튜닝 LightGBM 예비 점수로, 최종 모델이 아니에요. 모델 성능은 AI 저장소 비교표(12/11 선정)를 따라요. 변환기는 모델 카드에 학습 구간(`train_period`)과 원본 `note`를 남겨서 `/api/models`에서도 예비 모델임을 알 수 있어요.

`related.parquet`의 관련 거래 ID 중 454개는 9월 7일 거래 파일에 포함되지 않아요. 이 샘플로 만든 서빙 파일은 포함된 거래 범위에서 관련 거래를 계산해요. 하루치 전체 빌드와 확정 목록 대조 결과는 [운영 기록](docs/운영기록.md)에 남겼어요.

## 🧰 기술 스택

| 구분 | 사용 |
|---|---|
| API | FastAPI · uvicorn · pydantic v2 |
| 데이터 | pandas · pyarrow(parquet) · numpy |
| 저장 | SQLite (의견 · 이력) |
| 테스트 · CI | pytest 259개 · GitHub Actions (PR마다 단위 테스트와 실제 Kafka 통합 테스트) |
| 메시지 | Kafka 4.3.1 (KRaft, Docker) · aiokafka |
| 관측 | Prometheus 3.16 (SLO 기록 규칙 · burn rate 알림, promtool 단위 테스트) · Grafana 13.4 · kafka-exporter |
| 준법감시 · 업무 알림 | Grafana · Prometheus · Alertmanager (Slack 웹훅 연결 가능) |
| CD | main의 CI 성공 후 GHCR 이미지 발행 · [배포 설정](docs/배포.md) |

### 준법감시 대시보드

Compose 실행 후 [Grafana 준법감시](http://localhost:3000/d/whiteeye-compliance)에서 확정 경보 대비 제외율, 미검토 목록, 의견 사유와 검토 시간을 확인할 수 있어요. 실제 재생에서 마감한 거래를 집계하고, 한 거래에 의견이 여러 건이면 제외율에는 최신 의견을 적용해요.

예시 데이터가 필요하면 `docker compose exec api python -m whiteeye_be.seed_reviews --days 7 --seed 7`을 실행하세요. 대시보드에서 실제와 예시를 선택할 수 있어요.

Slack을 연결하려면 `.env`의 `SLACK_WEBHOOK_URL`에 업무 채널 웹훅, `SLACK_OPS_WEBHOOK_URL`에 운영 채널 웹훅을 넣고 `docker compose up -d alertmanager`를 실행하세요. 예시 데이터는 Slack 알림 규칙에 포함되지 않아요.

> FE는 React + TypeScript([FE 저장소](https://github.com/WhiteEye-DL/WhiteEye-DL_FE)), 화면은 Vercel: [whiteeye-six.vercel.app](https://whiteeye-six.vercel.app/)

## 🔑 환경 변수

```bash
cp .env.example .env     # Compose 설정을 바꿀 때만 복사해요
```

| 변수 | 뜻 | 기본값 |
|---|---|---|
| `WHITEEYE_DATA_DIR` | 서빙 파일 폴더 | `data/serve` |
| `WHITEEYE_DB_PATH` | 의견 SQLite 파일 | `data/reviews.sqlite` |
| `WHITEEYE_K` | 하루 검토 목록 건수 | 미설정 시 앱 `500` · Compose `20` |
| `WHITEEYE_KAFKA` | Kafka 주소 | `localhost:9092` |
| `WHITEEYE_SCORER_IN_APP` | `1`이면 scorer를 API 안에서 돌림 (개발용, compose에서는 끔) | `0` |
| `WHITEEYE_AUDIT_DB` | audit 기록 SQLite | `data/audit.sqlite` |
| `WHITEEYE_RUN_ID` | 토픽 이름 앞부분 (`<run_id>.transactions` · `.alerts`) | `whiteeye` |
| `WHITEEYE_REVIEW_GENERATOR` | 심사 의견 생성 방식 `template` · `stored` (유료 LLM API 없음) | `template` |
| `WHITEEYE_REVIEW_STORE` | `stored`가 읽을 `<case_id>.json` 폴더(은행 시야는 그 아래 `view-<은행>/`, 예: `view-001/`) | `data/review_opinions` |
| `WHITEEYE_RESEARCH_DIR` | 연구 결과 묶음(manifest · metrics · case_comparison) 폴더. 없으면 연구 결과 API가 빈 목록 | 없음 |
| `WHITEEYE_TRACING` | `on`이면 OpenTelemetry 추적(Compose 기본 on) | `off` |
| `WHITEEYE_LAWS_PATH` | 법령 조각 `laws.jsonl` 경로 (팀 드라이브 가공 데이터, 커밋 금지). `stored`는 필수 — 없으면 서버가 시작하지 않아요 | 없음 |
| `WHITEEYE_PUBLIC_DEMO` | `1`이면 공개 체험 모드 — 재생 조작은 발표자만, 의견 · 보고서는 방문자(브라우저)마다 따로 저장해요([docs/시연.md](docs/시연.md) 5절) | `0` |
| `WHITEEYE_ADMIN_TOKEN` | 발표자 키. 이 값을 `X-WhiteEye-Admin-Token` 헤더로 보낸 요청은 재생을 조작하고 발표자 공간에 써요(커밋 금지) | 없음 |

## 🌿 브랜치 · PR

- 기본 브랜치는 `main`이에요. 작업 브랜치에서 변경하고 PR로 `main`에 반영합니다.
- 브랜치는 `종류/내용`(예: `feat/queue-api`) — 종류(`feat` `fix` `docs` `refactor`)대로 PR 라벨이 자동으로 붙어요.
- PR 제목은 **`[종류/작성자] 변경 내용`** 형식을 사용해요.
- 커밋 예: `feat: GET /queue 상위 K건 응답`
- 전체 규칙: [GitHub 컨벤션](https://github.com/WhiteEye-DL/.github/blob/main/CONTRIBUTING.md)

<div align="center">
<sub>🐦‍⬛ 흰 눈은 먼저 알아챕니다 · WhiteEye-DL · iM Digital Banker Academy 딥러닝 프로젝트</sub>
</div>
