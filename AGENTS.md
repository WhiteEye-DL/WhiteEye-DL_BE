# AGENTS.md — 이 저장소를 이어받는 AI(코덱스 · Claude)에게

담당자: 이성진 (서비스 · BE · DevOps). 이 문서만 읽고 바로 다음 Task를 이어서 할 수 있게 쓴다.
**답변 · 보고 · 커밋 메시지 · PR 본문은 전부 한국어로.**

## 1. 무엇을 만드나

과거 거래(IBM AML 데이터)를 시간순으로 다시 흘려 보내며, 모델 위험도 상위 K건으로 **오늘 검토 목록**을 만들고
담당자가 관련 거래를 보고 의견을 남기는 서비스. **「실시간 탐지」라고 쓰지 말고 「과거 거래 재생 시연」이라고 쓴다.**

- 목록 방식 (가): 그날 위험도(`score`) 상위 K건(기본 500). 모의 규칙은 자리를 차지하지 않고 표시만. K 밖 규칙 경보는 「목록 밖 규칙 경보」 탭
- 재생 중엔 시각 t까지로 **잠정 목록**, 24:00 마감 때 **확정 목록**. 속도와 무관하게 확정 목록은 같다
- 관련 거래: 2단계 · ±24시간 · 상위 10건, **t 이후 거래는 절대 근거로 쓰지 않음**

## 2. 문서 위치 (먼저 읽을 것)

| 문서 | 위치 | 비고 |
|---|---|---|
| 서비스 구상 (spec, 최상위 기준) | `../../docs/서비스_구상_이상거래_모니터링.md` (v2.0) | git 밖 로컬 폴더. 통과 조건은 7-6 |
| 구현 계획 (Task 목록) | `../../docs/superpowers/plans/2026-12-08-monitoring-mvp.md` | git 밖. Task마다 파일 · 인터페이스 · 테스트가 있음 |
| API 계약 | `docs/API.md` (v2.1) · 응답 예시 `docs/mock/*.json` | FE와의 약속. 키를 바꾸면 변경 이력 버전 올리고 FE에 알림 |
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
| 5 | 재생 엔진 | #8 | 열림 |
| 6 | API · WebSocket · 의견 저장 | #9 (#8 위에 쌓음) | 열림 |
| **6b** | **Kafka 재생 통로 — 다음 할 일** | — | Docker Desktop 필요 |
| 6c~6i, 7~10 | compose · 관측 · 복구 · CI · 알림 · CD · (추적) · FE · 확인 | — | 계획에 있음 |

계획과 다르게 정한 것(장부의 Ruling 요약):
- 목록 동점은 모델 `rank_in_day` 순 (tx_id 문자열 정렬 문제 회피)
- `criteria_for`(규칙 근거 번호)는 행마다 전체를 훑어 느림 → **실제 데이터로 바꾸기(Task 11) 전에 계좌별 색인으로 최적화 필요**
- 처리 건수(`processed`)는 분 단위 파일이 아니라 거래 시각으로 직접 셈 (분 단위는 t가 든 1분을 미리 셈)
- API 테스트는 `create_app(settings, start_ticker=False)` — 1초 틱이 테스트와 경쟁하지 않게. 틱 경로는 uvicorn을 직접 띄워 확인함
- 관련 거래 중 점수 파일에 없는 거래는 `score` · `rank`가 `null` (API.md v2.1)
- 배포 대상 미정. CD(6h)는 저장소 변수 `DEPLOY_TARGET`(빈값=건너뜀 / `vm` / `render`)로 갈림. Render 무료는 Kafka를 못 올려서 전체 시연은 VM + compose 쪽이 유력

## 5. 작업 방법

```bash
python -m venv .venv && .venv/Scripts/pip install -r requirements.txt     # Windows. macOS·Linux는 .venv/bin/
.venv/Scripts/pytest -q                                                    # 지금 56개 통과 (약 50초)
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
