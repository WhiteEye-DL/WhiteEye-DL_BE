<div align="center">

# ⚙️ WhiteEye-DL_BE

**거래별 위험점수 · 심사 큐 API**

![기간](https://img.shields.io/badge/%EA%B8%B0%EA%B0%84-2026.12.08%20~%2012.18-0A0A0A?style=flat-square) ![역할](https://img.shields.io/badge/%EB%8B%B4%EB%8B%B9-%EC%84%9C%EB%B9%84%EC%8A%A4-FF5A4E?style=flat-square) ![branch](https://img.shields.io/badge/PR-main%20%E2%86%90%20feat%2F-6B6B6B?style=flat-square)

![Python](https://img.shields.io/badge/Python-3776AB?style=flat-square&logo=python&logoColor=white) ![FastAPI](https://img.shields.io/badge/FastAPI-009688?style=flat-square&logo=fastapi&logoColor=white) ![PyG](https://img.shields.io/badge/PyTorch%20Geometric-3C2179?style=flat-square&logo=pyg&logoColor=white)

[모니터링 화면](https://whiteeye-six.vercel.app/) · [프로젝트 안내](https://whiteeye-dl.github.io/) · [조직](https://github.com/WhiteEye-DL) · [AI](https://github.com/WhiteEye-DL/WhiteEye-DL_AI) · [FE](https://github.com/WhiteEye-DL/WhiteEye-DL_FE)

</div>

---

AI 저장소에서 학습한 모델로 **거래별 위험점수**, **일별 상위 K건 심사 큐**, **근거 거래(관계망)** 를 내려주는 백엔드예요.

> ⚠️ 위험점수는 **검토 우선순위용**이에요. 범죄 확률이나 확정 판정이 아니고, 최종 판단은 담당자가 합니다.

## 🏗️ 구조

```mermaid
flowchart LR
  FE["🎨 FE<br/>심사 대시보드"] --> API["⚙️ FastAPI"]
  API --> M["🧠 모델 추론<br/>model_version = EXP 번호"]
  API --> DB[("🗄️ 점수 · 판단 DB")]
  M --> DB
  AI["🧪 AI 저장소<br/>체크포인트"] -.-> M
```

## 🔌 API (초안)

| 메서드 · 경로 | 하는 일 | 주요 응답 필드 | 기능 |
|---|---|---|:---:|
| `GET /queue?date=&k=` | 일별 상위 K건 심사 큐 | `transaction_id` `risk_score` `rank` `model_version` | F-01 |
| `GET /transactions/{id}` | 거래 상세 | 계좌 · 금액 · 시각 · `risk_score` | F-02 |
| `GET /transactions/{id}/graph` | 주변 관계망 · 근거 거래 | `nodes` `edges` `evidence_edges` | F-02 · F-03 |
| `POST /reviews` | 담당자 판단 저장 (정상 / 추가 조사 / 보류) | `review_id` `decision` | F-04 |
| `GET /models` | 모델별 비교 지표 | `model_version` `pr_auc` `recall_at_k` | F-05 |
| `POST /summaries` *(선택)* | LLM 근거 요약 | `summary` | F-06 |

> 기능 번호(F-)와 화면 번호(S-)는 노션 「서비스 명세」와 같아요. 응답 필드가 바뀌면 명세와 FE에 같이 알려 주세요.

## 🗄️ 데이터 모델

```mermaid
erDiagram
  TRANSACTIONS ||--o{ SCORES : has
  MODEL_VERSIONS ||--o{ SCORES : produces
  TRANSACTIONS ||--o{ REVIEWS : gets
  TRANSACTIONS {
    string transaction_id
    string from_account
    string to_account
    float amount
    datetime timestamp
  }
  SCORES {
    string transaction_id
    string model_version
    float risk_score
    int rank
  }
  MODEL_VERSIONS {
    string model_version
    string exp_id
    float pr_auc
    float recall_at_k
  }
  REVIEWS {
    string review_id
    string transaction_id
    string decision
    datetime reviewed_at
  }
```

## 🧰 기술 스택

| 구분 | 후보 | 상태 |
|---|---|:---:|
| API | FastAPI | 제안 |
| 모델 서빙 | PyTorch Geometric 체크포인트 로드 | 제안 |
| DB | SQLite → 필요하면 PostgreSQL | 제안 |
| 배포 | 미정 (FE 화면은 Vercel: [whiteeye-six.vercel.app](https://whiteeye-six.vercel.app/)) | — |

> FE는 React + TypeScript로 정했습니다([FE 저장소](https://github.com/WhiteEye-DL/WhiteEye-DL_FE)). 나머지는 첫 회의에서 확정합니다.

## 🔑 환경 변수

```bash
cp .env.example .env     # .env는 커밋하지 않아요
```

| 변수 | 뜻 |
|---|---|
| `MODEL_PATH` | 채택한 모델 체크포인트 경로 (AI 저장소의 EXP 번호와 맞추기) |

## 🌿 브랜치 · PR

- 브랜치는 **`main` 하나**만 둬요. 작업 브랜치를 `main`에서 따서 **PR로** 합쳐요 (직접 push 막힘, 승인은 필요 없음).
- 브랜치는 `종류/내용`(예: `feat/queue-api`) — 종류(`feat` `fix` `docs` `refactor`)대로 PR 라벨이 자동으로 붙어요.
- PR 제목은 **`[종류/이름] 내용`** — 예: `[feat/seongjin] 대기열 상위 K건 API`
- 커밋 예: `feat: GET /queue 상위 K건 응답`
- 전체 규칙: [GitHub 컨벤션](https://github.com/WhiteEye-DL/.github/blob/main/CONTRIBUTING.md)

<div align="center">
<sub>🐦‍⬛ 흰 눈은 먼저 알아챕니다 · WhiteEye-DL · iM Digital Banker Academy 딥러닝 프로젝트</sub>
</div>
