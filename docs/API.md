# API 계약 v3.12 (2026-12-16)

화면(FE)과 서버(BE), 모델(AI)이 서로 기다리지 않고 일하기 위한 약속입니다. 바꿀 때는 버전을 올리고 맨 아래 변경 이력에 남깁니다.

- 재생·검토용 REST 경로는 `/api` 아래에 있고, 재생 상태는 WebSocket `/ws/replay`로 갱신합니다.
- 시각: ISO 8601, 시간대 없음 (`"2022-09-09T12:30:00"`). 합성 데이터의 시뮬레이션 시각입니다.
- 거래 ID는 `tx_id`(AI 저장소 공통 코드와 같은 이름)
- **정답(`true_label`)과 정답 패턴 그룹 ID는 어떤 응답에도 들어가지 않습니다.**
- 이 서비스는 과거 거래 재생 시연입니다. 실시간 탐지가 아닙니다.
- 가짜 응답 예시는 [`docs/mock/`](mock/)에 있습니다. FE는 이 파일로 먼저 붙이면 됩니다.
- **Swagger**: 서버를 띄우고 `/docs`(Swagger UI) · `/redoc`을 열면 경로별 분류 · 설명 · 응답 예시(위 mock)를 볼 수 있습니다. 서버 없이 보려면 [`docs/openapi.json`](openapi.json)을 [editor.swagger.io](https://editor.swagger.io)에 불러오면 됩니다. 경로를 더하면 `whiteeye_be/openapi_docs.py` 표에도 넣고 `python -m whiteeye_be.openapi_docs`로 다시 만듭니다(빠지면 서버가 시작 안 함, 파일이 어긋나면 테스트 실패).

## 0. 오늘 검토 목록 — (가) 통합 목록

- 그날 거래 전체를 **모델 위험 점수(`score`, raw)** 로 정렬한 **상위 K건**(기본 500)이 오늘 검토 목록입니다.
- 정렬은 `score` 내림차순, 동점은 모델 파일의 `rank_in_day` 오름차순입니다. 모델 파일을 만들 때는 동점을 `tx_id` 오름차순으로 정리합니다.
- 모의 규칙에 걸린 거래는 목록 안에서 `rule_hits`로 표시만 합니다. 규칙이 목록 자리를 차지하지 않습니다.
- 규칙에 걸렸지만 상위 K에 못 든 거래는 **「목록 밖 규칙 경보」**로 따로 봅니다. 「AI가 조사 대상에서 뺐다」는 뜻이 아니며, 보고 의무 판단은 담당자 몫입니다.
- 재생 중에는 「지금까지 처리된 거래」 중 상위 K가 **잠정 목록**, 24:00 마감 후 하루 전체 상위 K가 **확정 목록**입니다.

## 1. 공통 모양

### Row — 거래 한 건

```json
{
  "tx_id": "4102331",
  "timestamp": "2022-09-09T12:04:00",
  "sender": "011-80A1B2C3",
  "receiver": "0220-80D4E5F6",
  "amount_usd": 18250.5,
  "payment_format": "ACH",
  "score": 6.412,
  "rank": 7,
  "rule_hits": [{"rule_id": "R-01", "reason": "고액 송금 (USD 10,000 이상)"}],
  "criteria": [1, 3],
  "cluster_id": "G2",
  "review": {"opinion": "investigate", "created_at": "2026-12-09T15:02:11"}
}
```

| 칸 | 뜻 |
|---|---|
| `sender`, `receiver` | 계좌 ID = 은행 + 계좌 (AI 저장소 공통 규칙) |
| `score` | 모델 raw score(로짓 · margin). 확률로 포화시키지 않은 값. 화면에서는 「검토 우선순위용 · 확정 판정 아님」 |
| `rank` | 그날 순위. 잠정 목록에서는 지금까지 처리된 거래 중 순위, 마감 후에는 `rank_in_day` |
| 관련 거래 응답 | 점수 파일에 없는 거래는 `score: null`입니다. `related[].row.rank`는 항상 `null`이며 관련 거래의 표시 순서는 `related[].rank`를 사용합니다. |
| `rule_hits` | 걸린 모의 규칙과 사유. 없으면 `[]`. 모의 규칙은 은행의 실제 규칙이 아님 |
| `criteria` | 심사 기준 ①~⑤ 중 해당하는 번호(①·②·③·⑤는 기준 분 이전 24시간, ④는 전체 이전 이력이며 판단 불가는 제외) |
| `cluster_id` | 관측 연결 묶음. 마감 전에는 `null` |
| `review` | 가장 최근 담당자 의견. 없으면 `null` |

### Snapshot — 재생 상태 전체

WebSocket 메시지이자 재생 관련 REST의 응답입니다. 예시: [`mock/snapshot_playing.json`](mock/snapshot_playing.json), [`mock/snapshot_closed.json`](mock/snapshot_closed.json)

| 칸 | 뜻 |
|---|---|
| `type` | 항상 `"snapshot"` |
| `day`, `t` | 재생일, 재생 시계 |
| `processed_until` | Kafka로 처리가 끝난 시각. 목록 · 근거 · 건수는 **min(t, processed_until)** 까지만 반영 |
| `lag_seconds` | 실제 시간 기준 처리 지연(초). [Task 6c](https://github.com/WhiteEye-DL/WhiteEye-DL_BE/pull/12)는 `t − processed_until`을 실제 1초에 진행하는 재생 초(`speed × 60`)로 나눕니다. [Task 6d](https://github.com/WhiteEye-DL/WhiteEye-DL_BE/pull/14)는 아직 처리 확인이 오지 않은 가장 오래된 창을 보낸 뒤 흐른 실제 초를 반환합니다. 모든 창이 확인되면 `0`입니다. |
| `playing`, `speed`, `closed` | 재생 중 여부, 「1초 = N분」(`1` · `10` · `60`), 마감 여부 |
| `k`, `model_run_id` | 목록 크기, 점수를 만든 모델 |
| `processed` | 처리된 거래 수 |
| `queue_status` | `"provisional"`(잠정) / `"confirmed"`(확정) |
| `queue_top` | 목록 앞 50건 (Row) |
| `n_rule_hits` | 지금까지 규칙에 걸린 거래 수 |
| `n_rule_in_queue`, `n_rule_outside` | 그중 목록 안 / 목록 밖 |
| `rule_outside_recent` | 목록 밖 규칙 경보 최근 50건 (Row) |
| `n_clusters` | 관측 연결 묶음 수. 마감 전 `null` |
| `dropped` | 잠정 목록에 나왔다가 확정에서 빠진 `tx_id` |

## 2. REST

| 메서드 · 경로 | 보내는 것 | 받는 것 (mock) | 오류 |
|---|---|---|---|
| `GET /api/days` | — | `["2022-09-09","2022-09-10"]` ([days](mock/days.json)) | — |
| `POST /api/replay/load` | `{"day":"2022-09-09","start":"12:30"}` (`start` 생략 시 00:00) | Snapshot | 형식 틀림 422 |
| `POST /api/replay/play` · `/pause` | — | Snapshot | — |
| `POST /api/replay/speed` | `{"minutes_per_sec":60}` | Snapshot | 1 · 10 · 60 외 422 |
| `GET /api/replay/state` | — | Snapshot | — |
| `GET /api/days/{day}/queue` | — | 확정 목록 K건 ([queue](mock/queue.json)) | 마감 전 409 |
| `GET /api/days/{day}/rule-outside` | — | 목록 밖 규칙 경보 ([rule_outside](mock/rule_outside.json)) | 마감 전 409 |
| `GET /api/transactions/{tx_id}/related?m=10` | — | 관련 거래 ([related](mock/related.json)) | 없거나 아직 안 보이는 거래 404 (내용 없이) |
| `GET /api/transactions/{tx_id}/case-facts` | — | 심사 사실 요약 CaseFacts ([case_facts](mock/case_facts.json)) | 없거나 아직 안 보이는 거래 · 점수 파일에 없는 거래 404 |
| `POST /api/reviews` | `{"tx_id","opinion","reason","by"?}` | Review, 201 | 사유 공백 · 잘못된 의견 · `by` 공백 422, 안 보이는 거래 404 |
| `GET /api/reviews?day=2022-09-09` | — | 지금 시야(`view_bank`)에서 저장한 `[Review]` ([reviews](mock/reviews.json)) | — |
| `GET /api/reviews/{tx_id}/history` | — | 지금 시야에서 저장한 그 거래의 의견 이력, 오래된 순 ([history](mock/review_history.json)) | — |
| `POST /api/transactions/{tx_id}/review-assist` | — | 심사 의견 생성 · 검증 결과 ([review_assist](mock/review_assist.json)) | 안 보이는 거래 404, 생성 불가(저장된 의견 없음) 503 |
| `GET /api/transactions/{tx_id}/review-assist` | — | 지금 시야(`view_bank`)로 만든 가장 최근 결과 | 없으면 404(다른 시야로 만든 의견만 있어도 404) |
| `POST /api/reports` | `{"tx_id"}` | 모의 보고서 1판 ([report](mock/report.json)), 201 | 지금 시야에 담당자 의견 없음 · 이미 보고서 있음 409, 안 보이는 거래 404 |
| `PUT /api/reports/{report_id}` | `{"author","base_version","reviewer"?,"reviewer_narrative"?,"notes"?,"edit_reason"?,"status"?}` | 새 버전 | 검토자가 어느 버전 작성자와 같음 · 검토자 없는 `reviewed` · 작성자 공백 · `base_version` 없음 · 서술 · 메모를 고치는데 `edit_reason` 없음 · 고칠 수 없는 칸(`narrative` 등)을 보냄 422, `base_version`이 최신 아님 409, 없는 보고서 · 다른 시야 보고서 404 |
| `GET /api/reports/{report_id}/versions` | — | 모든 버전, 오래된 순 ([versions](mock/report_versions.json)) | 없는 보고서 · 다른 시야 보고서 404 |
| `GET /api/transactions/{tx_id}/report` | — | 지금 시야(`view_bank`)로 만든 그 거래 보고서의 최신 버전 | 없으면 404(다른 시야 보고서만 있어도 404) |
| `GET /api/models` | — | 모델 카드 목록 ([models](mock/models.json)) | — |
| `GET /api/research/runs?bank_id&scenario&model_id&status` | — | 연구 결과 묶음(manifest) 목록 ([research_runs](mock/research_runs.json)) | 조건이 틀리면 빈 목록 |
| `GET /api/research/metrics?bank_id&scenario&model_id&day&k&run_id&status` | — | 지표 행 목록 ([research_metrics](mock/research_metrics.json)) | 조건이 틀리면 빈 목록, `k`가 정수 아님 422 |
| `GET /api/research/case-comparison?tx_id&day&bank_id&scenario&model_id&run_id&status` | — | 같은 사례 비교 행 목록 ([research_case_comparison](mock/research_case_comparison.json)) | 조건이 틀리면 빈 목록, `tx_id`가 정수 아님 422 |

### Queue · RuleOutside

```json
{ "day": "2022-09-09", "k": 500, "model_run_id": "lgbm-rel-v1-s42",
  "n_rule_hits": 812, "n_rule_in_queue": 64, "n_rule_outside": 748, "n_clusters": 41,
  "items": [Row] }
```

### Related — 관련 거래 (근거)

```json
{
  "anchor": Row,
  "related": [ { "row": Row, "rank": 1, "relation": "보낸 계좌가 2시간 전 받은 돈", "method": "simple_direct" } ],
  "n_more": 4,
  "visible_until": "2022-09-09T12:29:50"
}
```

- `method`: `simple_direct`(직접 연결) · `simple_hop`(2단계) · `learned`(연구 3 모델). 화면과 발표에 어떤 방식인지 표시합니다.
- 범위: 기준 거래의 보내는 · 받는 계좌에서 2단계 이웃, 기준 시각 ±24시간. **보이는 시각(`visible_until`)으로 먼저 자른 뒤** 상위 M건(기본 10). 넘치는 건수는 `n_more`.
- `visible_until`은 서버가 정합니다: 재생 중 min(t, processed_until), 마감 후 그날 끝(23:59:59.999999). 24:00에 닿아 마감을 계산하는 동안에도 그날 끝을 넘지 않아 다음 날 00:00 거래는 보이지 않습니다. 다음 날을 불러온 뒤에 지난 날 거래를 열면 **그 거래 날의 끝**입니다(관련 거래 · CaseFacts · 저장하는 의견이 모두 그날 마감 때와 같음).

### CaseFacts — 심사 사실 요약 (RAG 입력)

형식은 공통 연동 명세 §2와 `schemas/case_facts.schema.json`을 따릅니다([예시](mock/case_facts.json)). 숫자는 모두 서버가 계산하고, LLM은 계산하지 않습니다.

- `as_of`는 그 거래의 `visible_until`입니다. 이 시각 뒤 거래는 `related` · 근거 · 집계 어디에도 넣지 않습니다.
- `criteria`: 서빙 파일의 심사 기준 ①~⑤와 같은 판정(`criteria_version: "be-v3-c1to5"`). 기준마다 계산값(`values`)과 근거 거래(`evidence_tx_ids`)를 붙입니다. 근거 거래는 기준마다 **최대 50건**(이번 거래에 가까운 것)이고, 넘치면 `unknowns`에 원래 건수를 적습니다(판정 값은 전체로 계산). 은행 시야면 템플릿 의견의 계좌 건수 문장에 「이 은행에서 보이는 거래로」를 붙입니다. 경계 조건(2026-12-10 합의):
  - 24시간 창은 `[tx_time − 24h, tx_time이 든 분의 시작)` — 같은 분 거래는 앞뒤를 알 수 없어 뺍니다(③ 연쇄 · ④ 이력도 같음)
  - ② 입금 후 송금: `{recv_usd_24h, amount_usd, recv_ratio}` — USD 환산값으로 비교
  - ④ 금액 급증: `{n_prior_sends, prior_median_usd, usd_to_median_ratio}`. 자기 이체와 환산값 없는 이전 송금을 제외하고, 환산된 이력이 3건 미만이거나 이번 송금을 환산할 수 없으면 `met: null`(판단 불가)
  - ⑤ 여러 계좌에서 모임: `{n_senders_to_receiver}` — 받는 계좌로 24시간 안에 송금한 서로 다른 계좌 수(이번 보내는 계좌 포함) ≥ 3, 근거는 그 입금 거래들
- `related`: 관련 거래 상위 10건(`/related`와 같은 범위) + ③ 연쇄 이동 근거 거래(`method: "criterion_chain"`, 범위 밖이어도 넣음). 기준 거래 뒤 거래는 `after_target: true`이고 심사 근거로 쓰지 않습니다. `direction`은 기준 계좌로 들어오면 `in`, 기준 계좌에서 나가면 `out`, 2단계 연결은 기준 거래보다 앞서면 `in`입니다.
- `aggregates`: 보내는 계좌의 송금 · 입금, 받는 계좌의 입금 건수와 USD 합계. 창은 기준 ①·②와 같은 `[tx_time − 24h, tx_time이 든 분의 시작)`이고 기준 거래 자신은 뺍니다.
- `unknowns`: 데이터에 없어 확인할 수 없는 것(데이터 시작 시각 이전 이력, 고객 정보 등).
- `view_bank`: 어느 은행의 관측 범위로 계산했나. 원본 은행 문자열(예 `"070"`) 또는 `null`(전체 시야). 공통 명세 INTERFACE §7-2.

#### 은행 시야 빌드 (`view_bank: "070"`, 공통 명세 §7-1 · D-F6)

빌드에 `--view-bank 070`을 주면 서빙 파일이 처음부터 070이 관여한 거래(보낸 은행 또는 받은 은행이 원본 문자열 `"070"`)만 담습니다. 그래서 오늘 검토 목록 · `/related` · CaseFacts · 마감 · 묶음 · 재생 모두 070이 볼 수 있는 거래만 씁니다. 경로 · 키는 그대로이고, CaseFacts의 판정 · 문장만 이렇게 달라집니다.
- `rank_in_day` · `rank`는 070 거래 안에서 날짜마다 1부터 다시 매긴 순위입니다(원래 순위 순서 유지).
- 070 계좌는 입출금이 다 보이고, 다른 은행 계좌는 070과 주고받은 거래만 보입니다.
- ③ 연쇄 이동: 보이는 거래로 3단계를 찾으면 `true`, 못 찾았는데 거슬러 올라간 길에 다른 은행 계좌가 있으면 `null`(판단 불가), 길이 모두 070 계좌면 `false`.
- ⑤ 여러 계좌에서 모임: 보이는 송금 계좌만 셉니다. 3곳 이상이면 `true`, 아니면 받는 계좌가 070 계좌일 때 `false`, 다른 은행 계좌면 `null`.
- ①·②·④는 보내는 계좌 자신의 거래라 정의 그대로 계산합니다. `aggregates`의 건수 · 합계도 070에서 보이는 거래만 셉니다.
- `unknowns`에 「상대 계좌의 다른 은행 거래는 이 은행에서 확인할 수 없음 …」이 늘 들어가고, ③ · ⑤가 `null`이면 그 이유 문장이 붙습니다(숫자를 넣지 않아 템플릿 의견의 `missing_info`에도 나갑니다).

### ReviewAssist — AI 심사 의견 (검증 후)

공통 연동 명세 §3 · §3-1을 따릅니다. **AI 권고일 뿐 담당자 결정이 아닙니다.** 담당자 결정은 `POST /api/reviews`의 `opinion`에만 저장하고, 이 응답으로 의견 칸을 미리 채우지 않습니다.

```json
{ "status": "ready", "mode": "template", "kb_version": null, "as_of": "2022-09-09T12:00:00", "generated_at": "...",
  "ai_assist": { "case_id", "facts": [{"text","refs"}], "inferences", "criteria", "citations",
                 "missing_info", "additional_checks", "ai_recommendation": "recommend_investigation", "generator": {...} },
  "validation": { "ok": true, "issues": [{"code","where","message","severity"}] },
  "sentences": [{ "where": "facts[0]", "text", "status": "ok|warning", "codes": [], "warnings": [] }],
  "facts_replaced_by_template": false }
```

- 생성 방식(`WHITEEYE_REVIEW_GENERATOR`): `template`(기본, CaseFacts 값으로 만든 문장 + 값 주소) · `stored`(전체 시야는 `WHITEEYE_REVIEW_STORE/<case_id>.json`, 은행 시야(`view_bank: "070"`)는 `WHITEEYE_REVIEW_STORE/view-070/<case_id>.json` — 전체 시야로 만든 저장본이 은행 화면 · 보고서에 나오지 않게 나눔, 하위 에이전트 생성 결과). 유료 LLM API는 부르지 않습니다.
- 검증기는 AI 저장소 `main` 사본(`whiteeye_be/vendor/review_validator`, 출처 커밋은 SOURCE.md)입니다.
- 법령 인용 검증(`WHITEEYE_LAWS_PATH`): 법령 조각 파일 `laws.jsonl`(가공 데이터, 저장소 밖 · 팀 드라이브) 경로를 주면 국내 법령 인용(`FTRA_Act-제4조-1` 같은 조각 ID)의 조 · 인용문을 원문과 대조합니다. 주지 않으면 조각 ID를 모르는 문서(`CITATION_UNKNOWN_DOC`)로 보고 숨깁니다. 그래서 `stored`는 이 경로가 없거나 파일이 없으면 **서버가 시작하지 않습니다**. `template`은 인용이 없어 없어도 됩니다.
- `kb_version`: 검증에 쓴 법령 조각 버전(`laws-<SHA-256 앞 12자리>`, 생성 쪽 `generator.kb_version`과 같은 값). 법령 파일 없이 검증했으면 `null`. 보고서 `5_suspicion_basis.ai_generator.kb_version`에도 남깁니다.
- `status`: `ready`(오류 없음, 경고만 있을 수 있음) · `blocked`(오류 문장이 있음 — `ai_assist`에서 빼고 `sentences`에 이유 코드를 남김. 사실 문장이 전부 실패하면 템플릿 사실 문장으로 바꾸고 `facts_replaced_by_template: true`) · `failed`(형식 · 권고 값 오류, `ai_assist: null`). 화면: `blocked`면 실패 문장 숨김 + 경고, `failed`면 재시도 버튼.
- `POST` · `GET`의 `sentences`에서 검증 실패 문장은 `{"where":"facts[4]","codes":["UNBOUND_NUMBER"]}`처럼 위치와 오류 코드만 제공합니다. 전체 결과가 `failed`이면 모든 문장의 원문을 숨깁니다. 검증 실패 위치의 진단 메시지는 고정 안내 문구로 응답하고, 기존에 저장된 결과에도 같은 규칙을 적용합니다.
- 결과는 쌓아 두고(덮어쓰지 않음) `GET`은 가장 최근 것을 돌려줍니다. 보고서 1판을 만들 때 최근 결과가 있으면 검증을 통과한 문장 · 인용 · 검증 결과를 씁니다(`5_suspicion_basis.ai_recommendation`은 담당자 의견과 다른 칸).
- 9/7 확정 목록 500건에 `template`을 돌리면 500건 모두 `ready`(인용 없음 경고만)입니다. 이 수치는 CaseFacts 기반 템플릿의 검증 결과입니다. 생성형 RAG 문장의 품질은 별도 평가합니다.

### Report — 모의 의심거래 보고서 초안

형식은 공통 연동 명세 §4와 `schemas/report_draft.schema.json`을 따릅니다. **실제 FIU 보고 양식이 아니며 범죄를 확정하지 않습니다**(`disclaimer`에 항상 들어감).

- 1판은 CaseFacts(그 시각 `visible_until` 기준)와 같은 시야의 그 거래 **가장 최근 담당자 의견**으로 서버가 만듭니다. 최근 심사 의견(ReviewAssist)이 있으면 검증을 통과한 문장 · 인용 · 검증 결과를 쓰고, 없으면 템플릿 문장만 씁니다(`validation: {ok: true, issues: []}`, `citations: []`).
- `sections`: 시행령 제7조 제1항 순서 — `1_institution` 보고기관 · `2_date_place` 거래 일자 · `3_counterparty` 상대방 · `4_transaction` 거래 내용 · `5_suspicion_basis` 의심 근거(해당 기준과 계산값 · 모델 점수 · 순위 · 담당자 의견 · `narrative`) · `6_analysis_notes` 분석 참고(관련 거래 · `unknowns` · `notes`).
- 수정(`PUT`)은 **새 버전을 더합니다.** 이전 버전은 지우거나 덮어쓰지 않습니다. 사람이 고칠 수 있는 칸은 `5_suspicion_basis.reviewer_narrative`(담당자 서술)와 `6_analysis_notes.notes`뿐입니다. 생성 서술 `narrative`와 거래 사실 · 기준 · 점수 칸은 읽기 전용이라, 원본 사실 · AI 문장과 담당자가 덧붙인 글이 섞이지 않습니다. 안 보낸 칸은 이전 버전 값을 이어받습니다.
- 서술 · 메모를 고치면 `edit_reason`(수정 이유)이 필요하고, 그 버전에 남습니다. 담당자 서술을 고치면 `validation_state`가 `validated` → `needs_revalidation`이 됩니다(사람이 쓴 글은 검증기를 거치지 않았다는 뜻, `validation`은 1판 생성 서술의 결과).
- 작성자 · 검토자는 인증 없이 이름만 받습니다(시연 범위).
- `author`는 그 버전을 쓴 사람, `reviewer`는 검토한 사람입니다. 검토자는 이 보고서의 **어느 버전도 쓰지 않은 사람**이고, **근거가 된 담당자 의견(`reviewer_opinion.by`)을 쓴 사람도 아니어야** 합니다(업무규정 제82조 제2항, 아니면 422). 의견 작성자 `by`는 `POST /api/reviews`에서 선택으로 받고(안 보내면 `null`, 그때는 보고서 작성자만 봅니다), 인증 없이 이름만 받습니다(시연 범위). `status`: `draft`(1판) · `revised`(수정) · `reviewed`(검토 완료, 검토자 필수).
- `base_version`(읽은 버전)은 필수입니다. 그사이 다른 버전이 생겼으면 409로 막습니다.
- 시야(`view_bank`)마다 거래 하나에 보고서 하나. `report_id`는 전체 시야 `R-<case_id>`(그대로), 은행 시야 `R-view-070-<case_id>`입니다. 같은 시야에서 다시 만들려 하면 409와 함께 기존 `report_id`를 알려 줍니다.
- 같은 DB를 써도 **지금 시야의 보고서만** 조회 · 수정합니다. 다른 시야의 `report_id`는 404입니다. 시야 칸이 없던 때 저장한 보고서는 전체 시야로 봅니다.

### Research — 연구 결과 (읽기 전용, 연구 화면 S1 · S2 전용)

공통 연동 명세 INTERFACE §7-3의 `manifest` · `metrics` · `case_comparison`을 **계산 없이 그대로** 내줍니다. AI가 미리 만든 결과 파일을 `WHITEEYE_RESEARCH_DIR` 폴더에 두면 서버가 시작할 때 읽습니다.

- 결과 묶음(run) 하나 = 파일 3개. AI `docs/result_contract`와 같은 배치 두 가지를 읽습니다: `<이름>.manifest.json` · `<이름>.metrics.json` · `<이름>.case_comparison.json`, 또는 `<폴더>/manifest.json` · `metrics.json` · `case_comparison.json` ([예시 묶음](mock/research/), 공통 명세 예시를 나눈 것).
- 시작할 때 공통 명세 스키마(`whiteeye_be/vendor/spec_schemas/`, 공통 명세 v0.6.2)로 검사합니다. 정해진 칸 밖의 값(정답 라벨 · 패턴 ID 포함), 정수 은행 ID, manifest와 다른 `run_id` · `bank_id` · `scenario` · `model_id` · `status`, C-ref가 아닌 행의 `rank_global`, 빠진 묶음 파일, 겹치는 `run_id`가 있으면 **서버를 띄우지 않습니다**. AI fixture 4세트와 12/12 예비 결과(`prelim_070`, A · B1)가 통과하는 것을 확인했습니다.
- `scenario`는 `A` · `B1` · `C-ref` · `pooled`(전체 은행 통합 학습 · 은행 시야 평가 = 메인 실험, v3.12), `day`는 검증 9/7 · 9/8 · 평가 9/9~18 · `all`(지표만)을 받습니다.
- compose에서는 호스트 폴더 `${WHITEEYE_RESEARCH_HOST_DIR:-./data/research}`를 `api`에만 읽기 전용(`/research`)으로 붙입니다. 결과 파일을 그 폴더에 두고 `api`를 다시 띄우면 됩니다(`down -v`로 지워지지 않음).
- `WHITEEYE_RESEARCH_DIR`이 없으면 세 경로 모두 빈 목록입니다. 화면은 결과가 없거나 `status = not_run`이면 N/A로 표시하고 가짜 수치로 채우지 않습니다. `preliminary`는 「예비」로 표시합니다.
- 조건(쿼리)은 모두 선택이고 같은 값인 행만 남깁니다. 정렬은 묶음 이름 순 → 파일 안 순서입니다.
- 이 경로의 C-ref(전체 시야 참고) 값은 연구 화면에서만 씁니다. 담당자 화면 · CaseFacts · RAG 입력에는 넣지 않습니다(INTERFACE §7-2).

### Review — 담당자 의견

`opinion`: `"priority_report"`(우선 보고 검토) · `"investigate"`(추가 조사) · `"exclude"`(제외). `reason`은 공백을 뺀 뒤 1자 이상.

```json
{
  "id": 12, "tx_id": "4102331", "day": "2022-09-09",
  "opinion": "exclude", "reason": "정기 급여 이체로 확인",
  "related_tx_ids": ["4101876", "4102017"],
  "visible_until": "2022-09-10T00:00:00",
  "alert_received_at": "2026-12-09T14:58:40",
  "created_at": "2026-12-09T15:02:11"
}
```

- 같은 거래에 다시 저장하면 새 행이 쌓입니다(덮어쓰지 않음). 현재 의견은 가장 최근 것.
- `day`, `related_tx_ids`, `visible_until`, `alert_received_at`은 서버가 채웁니다.

## 3. WebSocket `/ws/replay`

- 연결하자마자 현재 Snapshot을 한 번 보냅니다. 새로고침 · 재접속해도 같은 시각 · 같은 목록으로 돌아옵니다.
- 그 뒤 1초 틱마다(재생 중이거나 상태가 바뀌었을 때) Snapshot을 모든 연결에 보냅니다. REST로 상태를 바꾸면 바로 보냅니다.
- 화면에서 서버로 보내는 메시지는 없습니다. 조작은 REST로 합니다.
- WebSocket 연결이 끊기면 `GET /api/replay/state`로 재생 상태를 읽을 수 있습니다. 공개 체험에서는 방송의 목록 `review`가 항상 `null`이고 REST는 요청에 해당하는 공간의 검토 표시를 내려줍니다.

## 4. 모델(AI) → 서비스 파일

| 파일 | 열 | 비고 |
|---|---|---|
| `scores_<model_run_id>.parquet` | `tx_id, day, score, rank_in_day, model_run_id` | score는 raw. 동점은 tx_id 오름차순으로 순위 고정 |
| `rule_hits_v<번호>.parquet` | `tx_id, rule_id, reason_text` | 모의 규칙 버전 고정. 기준모델 · 평가 담당 |
| `related_<run_id>.parquet` (선택) | `anchor_tx_id, related_tx_id, rank, score, method` | 기준 시각 이전 거래만. 없으면 BE가 단순 방식으로 만듦 |
| `model_card_<model_run_id>.json` | 모델명, 학습 기간, 데이터 버전, Val 지표, 생성 시각, 커밋 해시 | `scenario` · `status` · `view_bank`가 있으면 그대로 넘김(예 `C-ref` · `reference`) |
| 거래 파일의 `from_bank` · `to_bank` (은행 시야 빌드에 필수) | 원본 은행 문자열 | 정수로 바꾸지 않음(012와 0012가 합쳐짐, DATA_SPEC §9-6). 계좌 ID `70:…`의 앞자리로 거르지 않음 |

- 서비스 파일에는 `true_label` · `split` · 정답 그룹 ID를 넣지 않습니다.
- 원본 거래(금액 · 통화 · 계좌 · 지급 방식)는 데이터 담당의 공통 데이터에서 `tx_id`로 붙입니다.

## 5. 운영 · 지표 (화면 밖)

- `GET /metrics`는 [관측 작업(Task 6d)](https://github.com/WhiteEye-DL/WhiteEye-DL_BE/pull/14)이 반영된 환경에서 Prometheus 지표를 제공합니다.
- **공개 체험 모드**(`WHITEEYE_PUBLIC_DEMO=1`, 외부에 공개한 시연 서버용 — 청중이 직접 눌러 보되 발표 상태는 안 바뀜):
  - 발표자 = `X-WhiteEye-Admin-Token`이 `WHITEEYE_ADMIN_TOKEN`과 같은 요청. 재생 조작(`/api/replay/*` 쓰기)은 발표자만 — 아니면 `403 {"detail": "공개 체험 서버에서는 재생을 발표자만 조작해요 — …"}`
  - 청중 = `X-WhiteEye-Visitor: <16~64자 [A-Za-z0-9_-]>`(화면이 브라우저마다 만드는 임의 ID). 의견 · 보고서 · 분석 의견 쓰기는 이 ID가 있어야 하고(없으면 403), 의견(`/reviews` · 이력 · 목록의 `review` · `related.anchor.review`)과 보고서(생성 · 수정 · 버전 · 거래별 최신) · 분석 의견(`/transactions/{tx_id}/review-assist` 생성 · 조회, 보고서 초안에 들어가는 분석 의견 포함)은 **그 방문자 공간에서만** 읽고 씀. 방문자 보고서 ID는 `R-…-u<해시 10자>`(방문자 ID 자체는 안 드러남)
  - 발표자 키가 있는 요청은 발표자 공간. 키도 방문자 ID도 없는(또는 형식이 틀린) 조회는 **빈 공간**이라 의견 · 보고서 · 분석 의견이 비어 나옴(발표자 기록이 키 없이 안 읽힘, v3.10). 마감 기록 · 준법감시 지표는 발표자 공간만 셈. 실시간 방송(`/ws/replay`)은 모두가 같은 재생을 보고, 방송에서 목록 `review`는 항상 `null`(v3.11)
  - 403에도 CORS 헤더가 붙음. 거절 수 `whiteeye_write_refused_total{route}`. 모드를 끄면 두 헤더는 무시(지금과 같음)

---

## 변경 이력

| 버전 | 날짜 | 작성자 | 수정 사항 |
|---|---|---|---|
| v1 | 2026-12-09 | 이성진 | 첫 계약 — Row · Snapshot · REST · Evidence · Review · WebSocket, Kafka 처리 완료 시각 |
| v2 | 2026-12-09 | 이성진 | 검토 목록 (가) 통합 위험 상위 K로 변경(규칙은 `rule_hits` 표시, 목록 밖 규칙 경보 분리) · 거래 ID `tx_id`, 점수 `score`(raw) · `rank` · 모델 파일 규격(AI 저장소 이름) · Evidence → Related(`method`) · 의견 이력 · 모델 카드 · mock 파일 |
| v2.1 | 2026-12-09 | 이성진 | 관련 거래 Row의 `score` · `rank`는 점수 파일에 없는 거래면 `null` (구현 반영) |
| v2.2 | 2026-12-09 | 이성진 | `GET /api/transactions/{tx_id}/case-facts` 추가 (공통 연동 명세 §2 CaseFacts, 기준 ①~④). 기존 경로 · 키 변화 없음 |
| v2.3 | 2026-12-10 | 이성진 | 모의 보고서 저장 · 수정 · 버전 API 추가 (공통 연동 명세 §4 · §5). 1판은 CaseFacts + 최근 담당자 의견 템플릿, 수정은 새 버전으로 쌓음. 기존 경로 · 키 변화 없음 |
| v2.3.1 | 2026-12-10 | 이성진 | 보고서 `PUT`: `base_version` 필수, `narrative` 대신 `reviewer_narrative` + `edit_reason`, `validation_state` 추가(양대천 #23 리뷰) |
| v2.4 | 2026-12-10 | 이성진 | `POST · GET /api/transactions/{tx_id}/review-assist` 추가(심사 의견 생성 template · stored + AI 검증기). 보고서 1판이 검증 통과 문장을 씀. 기존 경로 · 키 변화 없음 |
| v2.5 | 2026-12-10 | 이성진 | 심사 의견 생성·조회에서 숨긴 문장은 위치와 오류 코드만 제공하고, 보고서와 같은 공개 진단 규칙을 적용 |
| v2.5.1 | 2026-12-10 | 이성진 | 보고서 `5_suspicion_basis.ai_generator`(`mode` · `generated_at`) 추가 — 템플릿 · 저장본 · 실제 RAG 구분(양대천 #25 제안). 검증기를 AI `main`(2dfc77b)으로 갱신 |
| v3.0 | 2026-12-10 | 이성진 | 심사 기준 ⑤ 추가와 경계 조건(이재혁 동의): 같은 분 거래 제외, ② 값 이름 `recv_sum_24h`·`amount_paid` → `recv_usd_24h`·`amount_usd`(USD 비교), 자기 이체 집계 제외, ④ USD 비교와 환산 가능한 비자기 이체 이력 3건 미만 또는 기준 거래 환산 불가 시 `met: null`, `criteria_version: be-v3-c1to5`. **CaseFacts · 보고서 ②·④ 값 키가 바뀜** — 경로는 그대로 |
| v3.1 | 2026-12-11 | 이성진 | 심사 의견 검증에 법령 조각(`WHITEEYE_LAWS_PATH`)을 넘김 — RAG 조각 ID 인용이 전부 막히던 문제(이재혁 확인). 응답 `kb_version`, 보고서 `ai_generator.kb_version` 추가. `stored`는 법령 파일 없으면 시작 안 함. 기존 경로 · 키 변화 없음 |
| v3.2 | 2026-12-11 | 이성진 | 담당자 의견에 작성자 `by`(선택) 추가, 보고서 `reviewer_opinion.by`. 의견 작성자도 보고서 검토자가 될 수 없음(FE #14 규칙과 맞춤). 기존 경로 · 키 변화 없음 |
| v3.3 | 2026-12-12 | 이성진 | 070 은행 시야 빌드(`--view-bank 070`, 공통 명세 §7-1). CaseFacts에 `view_bank` 추가(전체 시야는 `null`). 은행 시야에서 ③ · ⑤가 다른 은행 구간에서 끊기면 `met: null`(D-F6), 순위는 070 안에서 1부터. 기존 경로 · 키 변화 없음 |
| v3.4 | 2026-12-12 | 이성진 | 연구 결과 읽기 전용 `GET /api/research/runs` · `metrics` · `case-comparison` 추가(INTERFACE §7-3, `WHITEEYE_RESEARCH_DIR`). 잘못된 결과 파일은 시작 때 막음. Swagger(`/docs`) 분류 · 설명 · 응답 예시와 `docs/openapi.json`(이미지에 `docs/mock` 포함, 없어도 앱은 뜸). `metrics` · `case-comparison`에도 `status` 조건. compose `api`에 결과 폴더 읽기 전용 연결. 기존 경로 · 키 변화 없음 |
| v3.5 | 2026-12-12 | 이성진 | #30 남은 일: CaseFacts 근거 거래 기준마다 최대 50건(넘치면 `unknowns`에 원래 건수) · 은행 시야 템플릿 계좌 건수 문장에 「이 은행에서 보이는 거래로」 · `stored` 은행 시야 저장본은 `view-070/` 폴더에서만 읽음 · 심사 의견을 시야(`view_bank`)와 함께 저장하고 같은 시야끼리만 조회 · 보고서에 씀(양대천 #32 리뷰, 예전 행은 전체 시야). 경로 · 키 변화 없음 |
| v3.6 | 2026-12-12 | 이성진 | 모의 보고서를 시야(`view_bank`)와 함께 저장하고 같은 시야끼리만 조회 · 생성 · 수정 · 버전 조회(#32 남은 일, 예전 행은 전체 시야). **은행 시야 `report_id`는 `R-view-070-<case_id>`**, 전체 시야 ID는 그대로. 경로 · 키 변화 없음 |
| v3.7 | 2026-12-12 | 이성진 | 담당자 의견과 마감 기록을 시야(`view_bank`)와 함께 저장 — 검토 목록의 `review` · 의견 목록 · 이력 · 보고서 1판 · 준법감시 지표가 지금 시야 것만 씀(#33 남은 일, 예전 행은 전체 시야). 전체 시야 의견만 있는 거래는 070에서 의견을 새로 남겨야 보고서를 만들 수 있음. 경로 · 키 변화 없음 |
| v3.8 | 2026-12-14 | 이성진 | 다음 날을 불러온 뒤 지난 날 거래를 열거나 의견을 저장하면 `visible_until` · `as_of`가 그 거래 날의 끝(#38 리뷰). 검증기를 AI `main`(b8f64cf)으로 갱신, 템플릿 ④ 문장 이름을 「금액 급증」으로 되돌림. 경로 · 키 변화 없음 |
| v3.10 | 2026-12-15 | 이성진 | 공개 체험 모드에서 키 · 방문자 ID 없는 조회는 발표자 공간 대신 빈 공간(코덱스 검토). 평소 모드 · 경로 · 키 변화 없음 |
| v3.11 | 2026-12-16 | 이성진 | 공개 체험 WebSocket의 검토 표시를 비움. 저장본이 없는 거래의 503 응답에 담당자 판단 · 보고서 작성 가능 안내 |
| **v3.12** | 2026-12-16 | 이성진 | 연구 결과 파일에 메인 실험 조건 `scenario = pooled`와 평가 구간 날짜 9/9~18 허용(공통 명세 v0.6.2). 시연 은행 001 결과를 싣기 위함. 경로 · 키 변화 없음, 기존 파일 그대로 유효 |
| **v3.9** | 2026-12-15 | 이성진 | 공개 체험 모드(`WHITEEYE_PUBLIC_DEMO` · `WHITEEYE_ADMIN_TOKEN`, 헤더 `X-WhiteEye-Admin-Token` · `X-WhiteEye-Visitor`) — 외부 공개 시연에서 재생은 발표자만, 의견 · 보고서는 방문자별(양대천 12/15 요청 · 청중 체험). 기본은 꺼짐이라 경로 · 키 변화 없음 |
