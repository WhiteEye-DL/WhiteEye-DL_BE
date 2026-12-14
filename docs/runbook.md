# Runbook — 알림이 떴을 때

> 알림의 `runbook_url`이 이 문서의 각 절을 가리킨다. 대시보드는 Grafana `http://localhost:3000` 「WhiteEye 운영」.
> SLO 기간은 「재생 1회」다. 재생 하루가 10분 속도로 2분 24초라서 burn rate 창을 1분 · 5분 · 30분으로 줄였다(30일 SLO가 아님).

## WhiteEyeFreshnessBurnFast

- **뜻**: 틱마다 잰 처리 지연(실제 초)이 5초를 넘는 비율이 1분 · 5분 창 모두 14.4%를 넘는다. 이대로면 재생 1회의 오류 예산(틱의 1%)을 몇 분 안에 다 쓴다.
- **먼저 볼 패널**: 운영 › 소비 그룹 lag → 단계별 틱 시간 p95 → 처리 지연
- **흔한 원인**
  - scorer가 죽었거나 멈춤 → `whiteeye-scorer` 그룹 lag가 계속 늘어남
  - 1시간 속도(부하 시험 조건) — SLO 대상이 아님
  - 노트북 자원 부족(Docker Desktop 메모리)
- **조치**
  1. `docker compose ps` → 죽은 서비스가 있으면 `docker compose start <이름>`
  2. 속도가 1시간이면 10분으로 낮춘다 (`POST /api/replay/speed {"minutes_per_sec": 10}`)
  3. lag가 0으로 돌아오는지, 처리 지연 패널이 5초 아래로 내려오는지 본다
- **되돌리기**: 해당 없음. 재생은 `POST /api/replay/load`로 처음부터 다시 할 수 있다. 화면은 watermark까지만 쓰므로 지연 중에도 미래 거래가 보이지 않는다.

## WhiteEyeFreshnessBurnSlow

- **뜻**: 5분 · 30분 창 모두 6%를 넘는다. 빠른 소진은 아니지만 계속 지연이 생긴다.
- **먼저 볼 패널**: 단계별 틱 시간 p95(어느 단계가 1초 예산을 쓰는지) · 초당 거래 수
- **흔한 원인**: 데이터가 커졌는데 보내기 · scorer 처리량이 못 따라감(운영기록 「개선 1」 참고), 다른 프로그램이 CPU를 씀
- **조치**: `scripts/bench_pipeline.py`로 같은 조건을 재현해 숫자를 남기고, 한 가지만 바꿔 다시 잰다. 결과는 `docs/운영기록.md`에
- **되돌리기**: 설정을 바꿨다면 이전 커밋으로 되돌리고 같은 조건으로 다시 잰다.

## WhiteEyeIntegrityBroken

- **뜻**: 결과가 틀렸다. 아래 중 하나 이상이 0이 아니다.
  - `whiteeye_reconcile_missing`: 점수 파일상 와야 하는 경보가 watermark까지 안 왔다 (audit가 대조)
  - `whiteeye_future_leak_total`: API가 응답 직전에 보이는 시각 뒤 행이나 불러온 날의 다음 날 행을 걸러 냈다 (통과 조건 ② 위반 시도)
  - `whiteeye_close_mismatch`: Kafka로 받은 행으로 만든 확정 목록이 `close_queue.parquet`와 다르다
- **먼저 볼 패널**: 운영 › 정합성 4칸 → 어느 숫자인지 확인
- **흔한 원인**
  - missing: scorer가 offset을 커밋한 뒤 보내기 전에 죽음(커밋 순서 버그) · 다른 점수 파일로 뜬 scorer
  - future_leak: 관련 거래 계산 · 목록 계산에서 기준 시각(`cut`) 대신 재생 시각(`t`)을 쓴 코드 변경
  - close_mismatch: 서빙 파일(`close_queue`)을 만든 점수 파일과 scorer가 읽는 점수 파일이 다름(데이터 교체 후 빌드를 안 다시 함)
- **조치**
  1. `docker compose logs scorer audit api --since 10m`
  2. missing이면 `docker compose exec audit python -c "import sqlite3; ..."`로 `alert_log`에서 빠진 tx_id 확인
  3. 서빙 파일을 바꿨다면 `docker compose run --rm prep` 대신 볼륨을 지우고(`docker compose down -v`) 다시 올린다
  4. 고친 뒤 같은 날을 다시 재생해 네 숫자가 0인지 확인한다
- **되돌리기**: 원인이 코드 변경이면 이전 이미지 태그로 되돌린다(Task 6h `scripts/deploy.sh`).
- 참고: 「중복으로 온 것」(`whiteeye_reconcile_duplicate`)은 최소 한 번 전달에서 정상적으로 생길 수 있어 이 알림에 넣지 않았다. 결과에 반영되면 close_mismatch로 잡힌다.
