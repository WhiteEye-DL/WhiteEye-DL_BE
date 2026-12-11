"""Grafana 「운영」 대시보드 JSON 생성 (docs/운영_설계.md C-3)."""
import json
import sys

DS = {"type": "prometheus", "uid": "prometheus"}
TEMPO = {"type": "tempo", "uid": "tempo"}
pid = 0


def target(expr, legend="", exemplar=False):
    t = {"datasource": DS, "expr": expr, "legendFormat": legend, "refId": chr(65 + target.n)}
    if exemplar:   # exemplar 점(trace_id)을 같이 그림 → 누르면 Tempo 추적 (Task 6i)
        t["exemplar"] = True
    return t


def panel(kind, title, x, y, w, h, exprs, unit=None, thresholds=None, desc="", extra=None, exemplar=False):
    global pid
    pid += 1
    tgts = []
    for i, (e, lg) in enumerate(exprs):
        target.n = i
        tgts.append(target(e, lg, exemplar))
    fc = {"defaults": {}, "overrides": []}
    if unit:
        fc["defaults"]["unit"] = unit
    if thresholds:
        fc["defaults"]["thresholds"] = {"mode": "absolute", "steps": thresholds}
        fc["defaults"]["color"] = {"mode": "thresholds"}
    p = {"id": pid, "type": kind, "title": title, "description": desc, "datasource": DS,
         "gridPos": {"x": x, "y": y, "w": w, "h": h}, "targets": tgts, "fieldConfig": fc}
    if kind == "stat":
        p["options"] = {"colorMode": "background", "graphMode": "none", "textMode": "value_and_name",
                        "reduceOptions": {"calcs": ["lastNotNull"]}}
    if extra:
        p.update(extra)
    return p


target.n = 0
GREEN_RED0 = [{"color": "green", "value": None}, {"color": "red", "value": 1}]
panels = [
    {"id": 100, "type": "row", "title": "SLO 상태 (재생 1회 기준)", "gridPos": {"x": 0, "y": 0, "w": 24, "h": 1}, "collapsed": False},
    panel("stat", "신선도 오류 예산 남음", 0, 1, 6, 5,
          [("1 - (whiteeye:freshness_bad_ratio:rate30m / 0.01)", "남은 예산")], unit="percentunit",
          thresholds=[{"color": "red", "value": None}, {"color": "orange", "value": 0}, {"color": "green", "value": 0.5}],
          desc="목표: 10분 속도에서 틱의 99%가 처리 지연 5초 이하. 0 아래면 예산 다 씀"),
    panel("stat", "정합성 (늘 0)", 6, 1, 12, 5,
          [("max(whiteeye_reconcile_missing) or vector(0)", "누락"),
           ("max(whiteeye_reconcile_duplicate) or vector(0)", "중복으로 온 것"),
           ("sum(whiteeye_future_leak_total) or vector(0)", "미래 근거"),
           ("max(whiteeye_close_mismatch) or vector(0)", "마감 불일치")],
          thresholds=GREEN_RED0,
          desc="보낸 · 받은 · 기대한 거래 대조. 중복으로 온 것은 최소 한 번 전달에서 생길 수 있고 결과에는 반영 안 됨"),
    panel("stat", "의견 저장 p95", 18, 1, 6, 5, [("whiteeye:review_p95_seconds:5m", "p95")], unit="s",
          thresholds=[{"color": "green", "value": None}, {"color": "red", "value": 0.3}], desc="목표 300ms 이하"),
    {"id": 101, "type": "row", "title": "원인 찾기", "gridPos": {"x": 0, "y": 6, "w": 24, "h": 1}, "collapsed": False},
    panel("timeseries", "초당 거래 수", 0, 7, 12, 8,
          [("rate(whiteeye_txn_published_total[30s])", "보낸 거래"),
           ("rate(whiteeye_alerts_received_total[30s])", "받은 경보")], unit="ops"),
    panel("timeseries", "소비 그룹 lag (메시지 수)", 12, 7, 12, 8,
          [("sum by (consumergroup, topic) (kafka_consumergroup_lag{consumergroup=~\"whiteeye-.*\"})", "{{consumergroup}} · {{topic}}")], unit="short"),
    panel("heatmap", "처리 지연 분포 (실제 초)", 0, 15, 12, 8,
          [("sum by (le) (rate(whiteeye_watermark_lag_hist_seconds_bucket[30s]))", "{{le}}")],
          extra={"options": {"calculate": False, "yAxis": {"unit": "s"}}}),
    panel("timeseries", "단계별 틱 시간 p95", 12, 15, 12, 8,
          [("histogram_quantile(0.95, sum by (le, stage) (rate(whiteeye_tick_duration_seconds_bucket[1m])))", "{{stage}}")],
          unit="s", exemplar=True,
          desc="점(exemplar)을 누르면 그 틱의 추적이 열린다: 보내기 → scorer → 반영 → 화면 전송 4구간 시간"),
    panel("timeseries", "처리 지연 (실제 초)", 0, 23, 24, 6,
          [("whiteeye_watermark_lag_seconds", "lag")], unit="s",
          thresholds=[{"color": "green", "value": None}, {"color": "red", "value": 5}],
          extra={"fieldConfig": {"defaults": {"unit": "s", "custom": {"thresholdsStyle": {"mode": "line"}},
                                              "thresholds": {"mode": "absolute", "steps": [
                                                  {"color": "green", "value": None}, {"color": "red", "value": 5}]}},
                                 "overrides": []}}),
    {"id": 102, "type": "row", "title": "추적 — 틱 하나가 화면까지 가는 길", "gridPos": {"x": 0, "y": 29, "w": 24, "h": 1},
     "collapsed": False},
    {"id": 103, "type": "table", "title": "느린 틱 (추적, 50ms 넘은 것)", "datasource": TEMPO,
     "description": "tick.publish에서 시작한 추적 중 전체가 50ms를 넘은 것. Trace ID를 누르면 4구간 시간이 보인다",
     "gridPos": {"x": 0, "y": 30, "w": 24, "h": 9},
     "targets": [{"datasource": TEMPO, "refId": "A", "queryType": "traceql", "limit": 20, "tableType": "traces",
                  "query": '{ name = "tick.publish" } && { traceDuration > 50ms }'}],
     "fieldConfig": {"defaults": {}, "overrides": []}},
]
dash = {
    "uid": "whiteeye-ops", "title": "WhiteEye 운영", "tags": ["whiteeye"], "timezone": "browser",
    "schemaVersion": 39, "refresh": "5s", "time": {"from": "now-15m", "to": "now"},
    "annotations": {"list": [
        {"builtIn": 1, "datasource": {"type": "grafana", "uid": "-- Grafana --"}, "enable": True, "hide": True,
         "iconColor": "rgba(0, 211, 255, 1)", "name": "Annotations & Alerts", "type": "dashboard"},
        {"datasource": {"type": "grafana", "uid": "-- Grafana --"}, "enable": True, "iconColor": "red",
         "name": "배포 · 장애 시험", "target": {"type": "tags", "tags": ["whiteeye"], "limit": 100}}]},
    "panels": panels,
}
json.dump(dash, open(sys.argv[1], "w", encoding="utf-8"), ensure_ascii=False, indent=2)
print("ok", len(panels))
