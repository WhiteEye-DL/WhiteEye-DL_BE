# API 계약 v1 (2026-12-09)

화면(FE)과 서버(BE)가 서로 기다리지 않고 일하기 위한 약속입니다. 바꿀 때는 이 문서의 버전을 올리고 맨 아래 변경 이력에 남깁니다.

- 주소: REST는 모두 `/api` 아래, 실시간 갱신은 WebSocket `/ws/replay`
- 시각: ISO 8601, 시간대 없음 (`"2022-09-09T12:30:00"`). 합성 데이터의 시뮬레이션 시각입니다.
- 금액: `amount_usd`는 보낸 금액을 USD로 환산한 실수
- **`true_label`(정답)과 정답 패턴 그룹 ID는 어떤 응답에도 들어가지 않습니다.**
- 이 서비스는 과거 거래 재생 시연입니다. 실시간 탐지가 아닙니다.

## 1. 공통 모양

### Row — 목록 · 근거에 나오는 거래 한 건

```json
{
  "transaction_id": "T000123",
  "timestamp": "2022-09-09T12:04:31",
  "amount_usd": 18250.5,
  "payment_format": "ACH",
  "risk_score": 0.912,
  "rule_ids": ["R-01", "R-04"],
  "criteria": [1, 3],
  "cluster_id": "G2",
  "final_rank": 7
}
```

| 칸 | 뜻 |
|---|---|
| `rule_ids` | 걸린 모의 규칙. 없으면 `[]` (= AI 후보 쪽) |
| `criteria` | 심사 기준 ①~④ 중 해당하는 번호. 거래 시각 이전 24시간만 봄 |
| `cluster_id`, `final_rank` | 하루 마감 전에는 `null` |

### Snapshot — 재생 상태 전체

WebSocket이 보내는 메시지이자 재생 관련 REST의 응답입니다.

```json
{
  "type": "snapshot",
  "day": "2022-09-09",
  "t": "2022-09-09T12:30:00",
  "processed_until": "2022-09-09T12:29:50",
  "lag_seconds": 10,
  "playing": true,
  "speed": 10,
  "closed": false,
  "k": 500,
  "processed": 221344,
  "n_rule": 31,
  "n_ai": 120,
  "overflow": 0,
  "gauge": 0.302,
  "ai_status": "provisional",
  "rule_recent": [],
  "ai_top": [],
  "n_clusters": null,
  "dropped": []
}
```

| 칸 | 뜻 |
|---|---|
| `t` | 재생 시계 |
| `processed_until` | Kafka로 처리가 끝난 시각. 목록 · 근거 · `processed`는 **min(t, processed_until)** 까지만 반영 |
| `lag_seconds` | `t − processed_until` (초). 화면의 「처리 지연」 표시용 |
| `speed` | 화면 기준 「1초 = N분」: `1` · `10` · `60` |
| `processed` | 처리된 거래 수 (분 단위 건수 합) |
| `n_rule`, `n_ai` | 규칙 경보 수, AI 후보 수 = max(0, k − n_rule) 안에서 |
| `overflow` | 처리량 초과 = max(0, n_rule − k) |
| `gauge` | (n_rule + n_ai) / k |
| `ai_status` | 마감 전 `"provisional"`(잠정), 마감 후 `"confirmed"`(확정) |
| `rule_recent` | 최근 규칙 경보 50건 (Row) |
| `ai_top` | AI 후보 상위 50건 (Row). 마감 후에는 확정 목록 앞 50건 |
| `n_clusters` | 관측 연결 묶음 수. 마감 전 `null` |
| `dropped` | 잠정 목록에 나왔다가 확정에서 빠진 transaction_id |

## 2. REST

| 메서드 · 경로 | 보내는 것 | 받는 것 | 오류 |
|---|---|---|---|
| `GET /api/days` | — | `["2022-09-09", "2022-09-10"]` | — |
| `POST /api/replay/load` | `{"day": "2022-09-09", "start": "12:30"}` (`start` 생략 시 00:00) | Snapshot | 형식 틀림 422 |
| `POST /api/replay/play` | — | Snapshot | — |
| `POST /api/replay/pause` | — | Snapshot | — |
| `POST /api/replay/speed` | `{"minutes_per_sec": 60}` | Snapshot | 1 · 10 · 60 외 422 |
| `GET /api/replay/state` | — | Snapshot | — |
| `GET /api/days/{day}/close` | — | Close (아래) | 아직 마감 전 409 |
| `GET /api/transactions/{id}/evidence` | — | Evidence (아래) | 없거나 아직 안 보이는 거래 404 (내용 없이) |
| `POST /api/reviews` | `{"transaction_id", "opinion", "reason"}` | Review, 201 | 사유 공백 · 잘못된 의견 422, 안 보이는 거래 404 |
| `GET /api/reviews?day=2022-09-09` | — | `[Review]` | — |

### Close

```json
{
  "day": "2022-09-09",
  "n_rule": 31, "n_ai": 469, "overflow": 0, "n_clusters": 12,
  "rule_alerts": [Row],
  "queue": [Row]
}
```

### Evidence — 근거 거래

```json
{
  "candidate": Row,
  "evidence": [Row],
  "n_more": 4,
  "visible_until": "2022-09-09T12:29:50"
}
```

- 범위: 후보의 보내는 · 받는 계좌에서 2단계 이웃, 후보 시각 ±24시간
- **보이는 시각(`visible_until`)으로 먼저 자른 뒤** 상위 30건. 넘치는 건수는 `n_more`
- `visible_until`은 서버가 정합니다: 재생 중 min(t, processed_until), 마감 후 그날 24:00

### Review — 담당자 의견

`opinion`: `"priority_report"`(우선 보고 검토) · `"investigate"`(추가 조사) · `"exclude"`(제외). `reason`은 공백을 뺀 뒤 1자 이상.

```json
{
  "id": 12,
  "transaction_id": "T000123",
  "day": "2022-09-09",
  "opinion": "exclude",
  "reason": "정기 급여 이체로 확인",
  "evidence_txn_ids": ["T000101", "T000117"],
  "visible_until": "2022-09-10T00:00:00",
  "created_at": "2026-12-09T15:02:11"
}
```

- 같은 거래에 의견을 다시 저장하면 새 행이 쌓입니다(고친 이력). 화면은 가장 최근 것을 현재 의견으로 씁니다.
- `day`, `evidence_txn_ids`, `visible_until`은 서버가 채웁니다.

## 3. WebSocket `/ws/replay`

- 연결하자마자 현재 Snapshot을 한 번 보냅니다. 새로고침 · 재접속해도 같은 시각 · 같은 목록으로 돌아옵니다.
- 그 뒤 1초 틱마다(재생 중이거나 상태가 바뀌었을 때) Snapshot을 모든 연결에 보냅니다.
- REST로 상태를 바꾸면(load · play · pause · speed) 바로 Snapshot을 보냅니다.
- 화면에서 서버로 보내는 메시지는 없습니다. 조작은 REST로 합니다.

## 4. 운영 · 지표 (화면 밖)

- `GET /metrics` — Prometheus 형식. 이름은 구현 계획 Task 6d · 6g를 따릅니다.

---

## 변경 이력

| 버전 | 날짜 | 작성자 | 수정 사항 |
|---|---|---|---|
| **v1** | 2026-12-09 | 이성진 | 첫 계약 — Row · Snapshot · REST · Evidence · Review · WebSocket. Kafka 처리 완료 시각(`processed_until` · `lag_seconds`) 포함 |
