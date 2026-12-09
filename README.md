<div align="center">

# ⚙️ WhiteEye-DL_BE

**과거 거래 재생 · 오늘 검토 목록 · 의견 기록 API**

![기간](https://img.shields.io/badge/%EA%B8%B0%EA%B0%84-2026.12.08%20~%2012.18-0A0A0A?style=flat-square) ![역할](https://img.shields.io/badge/%EB%8B%B4%EB%8B%B9-%EC%84%9C%EB%B9%84%EC%8A%A4-FF5A4E?style=flat-square) ![branch](https://img.shields.io/badge/PR-main%20%E2%86%90%20feat%2F-6B6B6B?style=flat-square)

![Python](https://img.shields.io/badge/Python-3776AB?style=flat-square&logo=python&logoColor=white) ![FastAPI](https://img.shields.io/badge/FastAPI-009688?style=flat-square&logo=fastapi&logoColor=white) ![PyG](https://img.shields.io/badge/PyTorch%20Geometric-3C2179?style=flat-square&logo=pyg&logoColor=white)

[모니터링 화면](https://whiteeye-six.vercel.app/) · [프로젝트 안내](https://whiteeye-dl.github.io/) · [조직](https://github.com/WhiteEye-DL) · [AI](https://github.com/WhiteEye-DL/WhiteEye-DL_AI) · [FE](https://github.com/WhiteEye-DL/WhiteEye-DL_FE)

</div>

---

AI 저장소에서 미리 계산한 **거래별 위험점수**로 **오늘 검토 목록(상위 K건)**, **관련 거래(근거)**, **담당자 의견 기록**을 내려주는 백엔드예요.

> ⚠️ 위험점수는 **검토 우선순위용**이에요. 범죄 확률이나 확정 판정이 아니고, 최종 판단은 담당자가 합니다.

## 🏗️ 구조

과거 거래를 시간순으로 **다시 흘려 보내는 재생 시연**이에요. 실시간 탐지가 아니고, 모델 점수는 AI 저장소에서 미리 계산한 파일을 읽어요.

```mermaid
flowchart LR
  AI["🧪 AI 저장소<br/>scores · rule_hits · model card"] -->|build| SV[("📦 서빙 파일<br/>parquet 5개")]
  SV --> RE["⏯️ 재생 엔진<br/>시각 t까지 계산"]
  RE --> API["⚙️ FastAPI<br/>REST · WebSocket"]
  API --> DB[("🗄️ 의견 SQLite<br/>덮어쓰지 않고 쌓음")]
  API --> FE["🎨 FE<br/>流 거래 흐름 · 今 오늘 검토"]
```

- **오늘 검토 목록**: 그날 거래 중 모델 위험도 상위 K건(기본 500). 모의 규칙은 목록 자리를 차지하지 않고 거래 옆에 표시만 해요. 규칙에 걸렸지만 K 밖인 거래는 「목록 밖 규칙 경보」로 따로 보여요.
- 재생 중에는 그 시각까지 처리된 거래로 **잠정 목록**, 24:00 마감 때 **확정 목록**을 만들어요. 재생 속도와 상관없이 확정 목록은 같아요.
- 거래를 열면 **그 시각까지의** 관련 거래(2단계 · ±24시간, 상위 10건)만 보여 줘요. 미래 거래는 근거로 쓰지 않아요.
- 재생은 **Kafka를 거쳐요**: 재생 시계가 움직일 때마다 그 사이 거래와 시각 표지(mark)를 `transactions`로 보내고, scorer가 점수 있는 거래만 `alerts`로 넘기고, 서버는 **받은 경보만으로** 목록을 만들어요. 화면은 받은 시각 표지(watermark)까지만 써서, Kafka가 늦어도 미래 거래가 보이지 않아요. 같은 거래가 두 번 와도 한 번만 세요.
- 관측 · 장애 복구 · CI/CD 설계는 [`docs/운영_설계.md`](docs/운영_설계.md)에 있어요.

## 🔌 API

**계약 전체는 [`docs/API.md`](docs/API.md)**, 응답 예시는 [`docs/mock/`](docs/mock/)에 있어요. FE는 mock으로 먼저 만들고 그대로 실제 서버에 붙이면 돼요(키 이름이 같은지 테스트로 확인해요).

| 메서드 · 경로 | 하는 일 |
|---|---|
| `GET /api/days` | 재생할 수 있는 날짜 |
| `POST /api/replay/load` · `play` · `pause` · `speed` | 재생 조작 (속도: 1초 = 1 · 10 · 60분) |
| `GET /api/replay/state` · `WS /ws/replay` | 재생 상태(스냅숏). WebSocket은 접속하자마자 한 번, 그 뒤 1초마다 |
| `GET /api/days/{day}/queue` · `/rule-outside` | 확정 목록 · 목록 밖 규칙 경보 (마감 전 409) |
| `GET /api/transactions/{tx_id}/related` | 관련 거래(근거). 아직 안 보이는 거래면 404 |
| `POST /api/reviews` · `GET /api/reviews?day=` · `GET /api/reviews/{tx_id}/history` | 담당자 의견 저장 · 목록 · 이력 |
| `GET /api/models` | 모델 카드 |

- 담당자 의견: `priority_report`(우선 보고 검토) · `investigate`(추가 조사) · `exclude`(제외). **사유는 꼭 적어야 해요.**
- 위험 점수는 검토 우선순위용이에요. 확정 판정이 아니에요.

## ▶️ 실행

**한 줄로 (Docker Desktop 필요)** — Kafka · scorer · audit · API가 뜨고, 서빙 파일이 없으면 가짜 데이터로 만들어요.

```bash
docker compose up -d --build     # http://localhost:8000/api/days
docker compose ps                # 전부 healthy인지
docker compose down -v           # 끄기 (-v: 데이터 볼륨까지 지움)
```

| 서비스 | 하는 일 |
|---|---|
| `kafka` | 메시지 통로 (KRaft 단일 노드) |
| `scorer` | 소비 그룹 `whiteeye-scorer` — transactions → 점수 있는 거래만 alerts |
| `audit` | 소비 그룹 `whiteeye-audit` — alerts를 따로 읽어 `alert_log`(SQLite)에 기록 보관 |
| `api` | FastAPI · WebSocket. alerts를 받아 목록을 만듦 · `/metrics` |
| `prometheus` · `grafana` · `kafka-exporter` | 관측. Grafana http://localhost:3000 「WhiteEye 운영」(로그인 없이 보기), Prometheus :9090 |

관측 설계 · SLO · 알림은 [`docs/운영_설계.md`](docs/운영_설계.md), 알림 대응은 [`docs/runbook.md`](docs/runbook.md), 측정 · 개선 기록은 [`docs/운영기록.md`](docs/운영기록.md).

**개발할 때 (코드를 고치며)**

```bash
python -m venv .venv && .venv/Scripts/pip install -r requirements.txt   # macOS · Linux는 .venv/bin/
python -m whiteeye_be.fake_data --out data/fake_inputs --seed 7         # 진짜 모델 파일 전까지 가짜 입력
python -m whiteeye_be.build --inputs data/fake_inputs --out data/serve   # 서빙 파일 5개
docker compose up -d --wait kafka                                         # Kafka만
WHITEEYE_DATA_DIR=data/serve WHITEEYE_SCORER_IN_APP=1 uvicorn whiteeye_be.api:app --port 8000   # scorer를 앱 안에서
pytest -q                                                                # 테스트 (Kafka가 떠 있으면 Kafka 통합 테스트도)
```

## 🗄️ 데이터

| 파일 | 칸 | 만드는 곳 |
|---|---|---|
| `scores_<model_run_id>` | `tx_id · day · score(raw) · rank_in_day · model_run_id` | AI |
| `rule_hits_v<번호>` | `tx_id · rule_id · reason_text` | 기준모델 · 평가 |
| 원본 거래 | `tx_id · timestamp · sender · receiver · amount_paid · payment_currency · amount_received · receiving_currency · payment_format` | 데이터 |
| 서빙 파일 5개 | `transactions · scores · rule_hits · close_queue · minute_counts` | 이 저장소 `build` |

> 정답(`true_label`)과 정답 패턴 그룹 ID는 서빙 파일 · API 어디에도 넣지 않아요. 빌드가 버려요.

## 🧰 기술 스택

| 구분 | 사용 |
|---|---|
| API | FastAPI · uvicorn · pydantic v2 |
| 데이터 | pandas · pyarrow(parquet) · numpy |
| 저장 | SQLite (의견 · 이력) |
| 테스트 · CI | pytest · GitHub Actions (PR마다 단위 테스트) |
| 메시지 | Kafka 4.3.1 (KRaft, Docker) · aiokafka |
| 관측 | Prometheus 3.16 (SLO 기록 규칙 · burn rate 알림, promtool 단위 테스트) · Grafana 13.4 · kafka-exporter |
| 다음 단계 | Alertmanager → 슬랙 · 준법감시 대시보드 |

> FE는 React + TypeScript([FE 저장소](https://github.com/WhiteEye-DL/WhiteEye-DL_FE)), 화면은 Vercel: [whiteeye-six.vercel.app](https://whiteeye-six.vercel.app/)

## 🔑 환경 변수

```bash
cp .env.example .env     # .env는 커밋하지 않아요
```

| 변수 | 뜻 | 기본값 |
|---|---|---|
| `WHITEEYE_DATA_DIR` | 서빙 파일 폴더 | `data/serve` |
| `WHITEEYE_DB_PATH` | 의견 SQLite 파일 | `data/reviews.sqlite` |
| `WHITEEYE_K` | 하루 검토 목록 건수 | `500` |
| `WHITEEYE_KAFKA` | Kafka 주소 | `localhost:9092` |
| `WHITEEYE_SCORER_IN_APP` | `1`이면 scorer를 API 안에서 돌림 (개발용, compose에서는 끔) | `0` |
| `WHITEEYE_AUDIT_DB` | audit 기록 SQLite | `data/audit.sqlite` |
| `WHITEEYE_RUN_ID` | 토픽 이름 앞부분 (`<run_id>.transactions` · `.alerts`) | `whiteeye` |

## 🌿 브랜치 · PR

- 브랜치는 **`main` 하나**만 둬요. 작업 브랜치를 `main`에서 따서 **PR로** 합쳐요 (직접 push 막힘, 승인은 필요 없음).
- 브랜치는 `종류/내용`(예: `feat/queue-api`) — 종류(`feat` `fix` `docs` `refactor`)대로 PR 라벨이 자동으로 붙어요.
- PR 제목은 **`[종류/이름] 내용`** — 예: `[feat/seongjin] 대기열 상위 K건 API`
- 커밋 예: `feat: GET /queue 상위 K건 응답`
- 전체 규칙: [GitHub 컨벤션](https://github.com/WhiteEye-DL/.github/blob/main/CONTRIBUTING.md)

<div align="center">
<sub>🐦‍⬛ 흰 눈은 먼저 알아챕니다 · WhiteEye-DL · iM Digital Banker Academy 딥러닝 프로젝트</sub>
</div>
