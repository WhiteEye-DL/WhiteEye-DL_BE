import re

import pandas as pd
import pytest
from fastapi.testclient import TestClient
from prometheus_client.parser import text_string_to_metric_families

from whiteeye_be import api
from whiteeye_be.api import create_app
from whiteeye_be.bus import MemoryBus
from whiteeye_be.config import Settings
from whiteeye_be.related import Related, RelatedItem

from .conftest import K
from .pipeline import Pump

DAY = "2022-09-09"
NAMES = [
    "whiteeye_replay_t_seconds", "whiteeye_watermark_lag_seconds", "whiteeye_watermark_lag_hist_seconds",
    "whiteeye_txn_published_total", "whiteeye_alerts_received_total", "whiteeye_alerts_duplicate_total",
    "whiteeye_tick_duration_seconds", "whiteeye_http_request_duration_seconds",
    "whiteeye_future_leak_total", "whiteeye_close_mismatch",
]


@pytest.fixture
def client(serve_dir, tmp_path):
    s = Settings(k=K, data_dir=serve_dir, db_path=tmp_path / "reviews.sqlite")
    with TestClient(create_app(s, bus=MemoryBus(), start_ticker=False, start_consumers=False)) as c:
        yield c


def pump(c) -> list[str]:
    st = c.app.state
    return Pump(st.engine, st.serving, st.bus, run_id="whiteeye", apply=st.handle).flush()


def samples(c) -> dict[str, float]:
    out = {}
    for fam in text_string_to_metric_families(c.get("/metrics").text):
        for s in fam.samples:
            labels = ",".join(f'{k}="{v}"' for k, v in sorted(s.labels.items()))
            out[f"{s.name}{{{labels}}}" if labels else s.name] = s.value
    return out


def value(c, pattern: str) -> float:
    return sum(v for k, v in samples(c).items() if re.fullmatch(pattern, k))


def test_metrics_exposed(client):
    client.post("/api/replay/load", json={"day": DAY, "start": "12:00"})
    client.post("/api/replay/play")
    pump(client)
    client.app.state.observe_lag()                      # 운영에서는 1초 틱마다
    client.post("/api/reviews", json={"tx_id": "nope", "opinion": "exclude", "reason": "x"})
    text = client.get("/metrics").text
    for name in NAMES:
        assert name in text, name
    assert value(client, r"whiteeye_txn_published_total") > 0
    assert value(client, r"whiteeye_alerts_received_total") > 0
    assert value(client, r"whiteeye_watermark_lag_hist_seconds_count") >= 1
    assert value(client, r'whiteeye_http_request_duration_seconds_count\{method="POST",route="/api/reviews",status="404"\}') == 1


def test_http_route_label_is_template(client):
    client.get("/api/transactions/12345/related")
    keys = [k for k in samples(client) if k.startswith("whiteeye_http_request_duration_seconds_count")]
    assert any('route="/api/transactions/{tx_id}/related"' in k for k in keys)
    assert not any("12345" in k for k in keys)


def test_future_leak_counted_and_dropped(client, served, monkeypatch):
    client.post("/api/replay/load", json={"day": DAY, "start": "12:00"})
    pump(client)
    e = client.app.state.engine
    anchor = e.snapshot()["queue_top"][0]["tx_id"]
    tx = served.txns
    future = tx[(tx["day"] == DAY) & (tx["timestamp"] > "2022-09-09 13:00")].iloc[0]["tx_id"]
    past = tx[(tx["day"] == DAY) & (tx["timestamp"] < "2022-09-09 11:00")].iloc[0]["tx_id"]
    fake = Related(items=[RelatedItem(past, 1, 1, "x", "simple_direct"), RelatedItem(future, 2, 1, "x", "simple_direct")],
                   n_more=0, visible_until=e.cut)
    monkeypatch.setattr(client.app.state.index, "related", lambda *a, **kw: fake)
    body = client.get(f"/api/transactions/{anchor}/related").json()
    assert [x["row"]["tx_id"] for x in body["related"]] == [past]
    assert value(client, r'whiteeye_future_leak_total\{day="2022-09-09",route="related"\}') == 1


def test_future_leak_counted_even_if_cut_is_wrong(client, served, monkeypatch):
    """보이는 시각(cut) 자체가 다음 날로 틀려도 그날 끝을 넘은 행은 빼고 센다 (#39 리뷰 — 예전에는 0으로 나왔다)"""
    client.post("/api/replay/load", json={"day": DAY, "start": "12:00"})
    pump(client)
    anchor = client.app.state.engine.snapshot()["queue_top"][0]["tx_id"]
    tx = served.txns
    past = tx[(tx["day"] == DAY) & (tx["timestamp"] < "2022-09-09 11:00")].iloc[0]["tx_id"]
    next_day = tx[tx["timestamp"] >= "2022-09-10"].iloc[0]["tx_id"]
    wrong = pd.Timestamp("2022-09-10 23:00")
    monkeypatch.setattr(api, "day_end", lambda day: wrong)      # 거래별 보이는 시각을 정하는 쪽도 같이 틀리게
    monkeypatch.setattr(type(client.app.state.engine), "cut", property(lambda self: wrong))
    fake = Related(items=[RelatedItem(past, 1, 1, "x", "simple_direct"), RelatedItem(next_day, 2, 1, "x", "simple_direct")],
                   n_more=0, visible_until=wrong)
    monkeypatch.setattr(client.app.state.index, "related", lambda *a, **kw: fake)
    body = client.get(f"/api/transactions/{anchor}/related").json()
    assert [x["row"]["tx_id"] for x in body["related"]] == [past]
    assert value(client, r'whiteeye_future_leak_total\{day="2022-09-09",route="related"\}') == 1


def test_close_mismatch_zero_on_clean_run(client):
    client.post("/api/replay/load", json={"day": DAY})
    pump(client)
    client.post("/api/replay/speed", json={"minutes_per_sec": 60})
    client.post("/api/replay/play")
    client.app.state.engine.step(10_000)
    assert pump(client) == ["closed"]
    assert value(client, r'whiteeye_close_mismatch\{day="2022-09-09"\}') == 0
    assert 'whiteeye_close_mismatch{day="2022-09-09"}' in samples(client)


def test_close_mismatch_counts_difference(client, monkeypatch):
    """파일 목록과 Kafka로 만든 목록이 다르면 그 차이를 센다"""
    st = client.app.state
    cq = st.serving.close_queue
    first = cq[cq["day"] == DAY]["tx_id"].iloc[0]
    monkeypatch.setattr(st.serving, "close_queue", cq[cq["tx_id"] != first])
    client.post("/api/replay/load", json={"day": DAY})
    pump(client)
    client.post("/api/replay/speed", json={"minutes_per_sec": 60})
    client.post("/api/replay/play")
    st.engine.step(10_000)
    pump(client)
    assert value(client, r'whiteeye_close_mismatch\{day="2022-09-09"\}') == 1


def test_future_leak_starts_at_zero_for_loaded_day(client):
    """불러온 날의 미래 행 수가 0으로 먼저 생긴다 — 운영 상태 날짜별 마감 점검에서 「0」과 「값 없음」을 가른다"""
    client.post("/api/replay/load", json={"day": DAY, "start": "12:00"})
    got = samples(client)
    for route in ("related", "snapshot"):
        assert got[f'whiteeye_future_leak_total{{day="{DAY}",route="{route}"}}'] == 0
