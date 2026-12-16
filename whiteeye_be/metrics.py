"""API 프로세스 지표 (docs/운영_설계.md C-1). 앱마다 레지스트리를 따로 둔다 — 테스트가 앱을 여러 번 만들어도 충돌 없음."""
from __future__ import annotations

from collections import Counter as Counts, defaultdict
from datetime import datetime
import json
from statistics import median, quantiles

from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram
from prometheus_client.core import GaugeMetricFamily

from .reviews import ReviewStore

LAG_BUCKETS = (0.25, 0.5, 1, 2, 3, 5, 8, 13, 30, 60)          # 5가 경계 — 신선도 SLO
TICK_BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5)
HTTP_BUCKETS = (0.01, 0.025, 0.05, 0.1, 0.2, 0.3, 0.5, 1, 2)     # 0.3이 경계 — 의견 저장 p95 SLO


FUTURE_ROUTES = ("related", "snapshot")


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
        self.write_refused = Counter("whiteeye_write_refused", "공개 체험 모드에서 거절한 쓰기 요청 수(재생 조작 · 방문자 ID 없음)", ["route"],
                                     registry=r)
        self.future_leak = Counter("whiteeye_future_leak", "응답 직전에 걸러 낸 미래 행 수 (0이어야 함) — 불러온 날별",
                                   ["route", "day"], registry=r)
        self.close_mismatch = Gauge("whiteeye_close_mismatch",
                                    "Kafka로 만든 확정 목록 vs close_queue 파일 tx_id 차이 수", ["day"], registry=r)
        for stage in ("publish", "apply", "broadcast"):
            self.tick.labels(stage=stage)

    def watch_day(self, day: str | None) -> None:
        """불러온 날의 미래 행 수를 0으로 미리 만든다 — 날짜별 마감 점검에서 「0」과 「값 없음」을 가른다"""
        if day:
            for route in FUTURE_ROUTES:
                self.future_leak.labels(route=route, day=day)


class ComplianceCollector:
    """저장된 마감 경보와 검토 이력으로 스크레이프 시점의 값을 계산한다."""

    def __init__(self, store: ReviewStore):
        self.store = store

    def collect(self):
        days, alerts, reviews = self.store.compliance_snapshot()
        latest = {(row["day"], row["is_sample"], row["tx_id"]): row for row in reviews}
        alert_counts, review_counts, rule_presence = Counts(), Counts(), Counts()
        pending, outside, outside_reviewed = Counts(), Counts(), Counts()

        for alert in alerts:
            day, sample = alert["day"], alert["is_sample"]
            cohort = str(bool(sample)).lower()
            reviewed = latest.get((day, sample, alert["tx_id"]))
            place = "queue" if alert["in_queue"] else "outside"
            rule_ids = json.loads(alert["rule_ids"])
            for rule in rule_ids or ["-"]:
                alert_counts[cohort, place, rule] += 1
                if reviewed:
                    review_counts[cohort, place, rule, reviewed["opinion"]] += 1
            if reviewed:
                rule_presence[cohort, place, str(bool(rule_ids)).lower(), reviewed["opinion"]] += 1
            if alert["in_queue"]:
                pending[cohort, day] += int(reviewed is None)
            else:
                outside[cohort, day] += 1
                outside_reviewed[cohort, day] += int(reviewed is not None)

        short = Counts({("false", "exclude"): 0, ("true", "exclude"): 0})
        reason_counts = Counts()
        latency_values = defaultdict(list)
        for row in reviews:
            cohort = str(bool(row["is_sample"])).lower()
            reason = " ".join(row["reason"].split())
            reason_counts[cohort, reason] += 1
            if len(reason.replace(" ", "")) < 5:
                short[cohort, row["opinion"]] += 1
            if row["alert_received_at"]:
                received = datetime.fromisoformat(row["alert_received_at"])
                created = datetime.fromisoformat(row["created_at"])
                latency_values[cohort].append(max(0.0, (created - received).total_seconds()))
        repeated = Counts({("true",): 0, ("false",): 0})
        for (cohort, _), n in reason_counts.items():
            if n >= 3:
                repeated[cohort,] += n
        latency = {}
        for cohort, values in latency_values.items():
            latency[cohort, "0.5"] = median(values)
            latency[cohort, "0.9"] = quantiles(values, n=10, method="inclusive")[8] if len(values) > 1 else values[0]

        closed = {}
        for row in days:
            key = str(bool(row["is_sample"])).lower(), row["day"]
            closed[key] = row["closed_at"]
            pending[key] += 0
            outside[key] += 0
            outside_reviewed[key] += 0

        for name, description, labels, values in (
            ("alerts", "확정 경보 수", ["place", "rule_id"], alert_counts),
            ("reviews", "확정 경보별 최신 의견 수", ["source", "rule_id", "opinion"], review_counts),
            ("review_rule_presence", "규칙 적용 여부별 최신 의견 수", ["source", "has_rule", "opinion"], rule_presence),
            ("review_reason_short", "공백을 제외하면 5자 미만인 사유의 의견 수", ["opinion"], short),
            ("review_reason_repeated", "같은 사유가 3회 이상 기록된 의견 수", [], repeated),
            ("queue_pending", "미검토 확정 목록 건수", ["day"], pending),
            ("review_latency_seconds", "경보 수신부터 의견 저장까지 걸린 실제 초", ["quantile"], latency),
            ("rule_outside", "목록 밖 규칙 경보 건수", ["day"], outside),
            ("rule_outside_reviewed", "검토가 완료된 목록 밖 규칙 경보 건수", ["day"], outside_reviewed),
            ("review_day_closed_timestamp_seconds", "재생 마감이 확인된 실제 시각", ["day"], closed),
        ):
            family = GaugeMetricFamily(f"whiteeye_{name}", description, labels=["sample", *labels])
            for label_values, value in values.items():
                family.add_metric(list(label_values), value)
            yield family
