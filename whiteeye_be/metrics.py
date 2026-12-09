"""API 프로세스 지표 (docs/운영_설계.md C-1). 앱마다 레지스트리를 따로 둔다 — 테스트가 앱을 여러 번 만들어도 충돌 없음."""
from __future__ import annotations

from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram

LAG_BUCKETS = (0.25, 0.5, 1, 2, 3, 5, 8, 13, 30, 60)          # 5가 경계 — 신선도 SLO
TICK_BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5)
HTTP_BUCKETS = (0.01, 0.025, 0.05, 0.1, 0.2, 0.3, 0.5, 1, 2)     # 0.3이 경계 — 의견 저장 p95 SLO


class Metrics:
    def __init__(self):
        r = self.registry = CollectorRegistry()
        self.replay_t = Gauge("whiteeye_replay_t_seconds", "재생 시각 (unix 초)", registry=r)
        self.lag = Gauge("whiteeye_watermark_lag_seconds", "처리 확인을 기다리는 가장 오래된 창의 대기 시간 (실제 초)", registry=r)
        self.lag_hist = Histogram("whiteeye_watermark_lag_hist_seconds", "재생 및 마감 확인 대기 중 틱마다 관측한 처리 지연 (실제 초)",
                                  buckets=LAG_BUCKETS, registry=r)
        self.published = Counter("whiteeye_txn_published", "transactions로 보낸 거래 수", registry=r)
        self.received = Counter("whiteeye_alerts_received", "alerts에서 받은 경보 수 (중복 포함)", registry=r)
        self.duplicate = Counter("whiteeye_alerts_duplicate", "이미 받은 tx_id가 또 온 수 (결과에는 반영 안 됨)",
                                 registry=r)
        self.tick = Histogram("whiteeye_tick_duration_seconds", "틱 단계별 걸린 시간", ["stage"],
                              buckets=TICK_BUCKETS, registry=r)
        self.http = Histogram("whiteeye_http_request_duration_seconds", "HTTP 요청 시간", ["route", "method", "status"],
                              buckets=HTTP_BUCKETS, registry=r)
        self.future_leak = Counter("whiteeye_future_leak", "응답 직전에 걸러 낸 미래 행 수 (0이어야 함)", ["route"],
                                   registry=r)
        self.close_mismatch = Gauge("whiteeye_close_mismatch",
                                    "Kafka로 만든 확정 목록 vs close_queue 파일 tx_id 차이 수", ["day"], registry=r)
        for route in ("related", "snapshot"):
            self.future_leak.labels(route=route)
        for stage in ("publish", "apply", "broadcast"):
            self.tick.labels(stage=stage)
