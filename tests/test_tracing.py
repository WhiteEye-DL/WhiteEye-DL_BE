"""Task 6i — 틱 하나 = 추적 하나. 메모리 통로 + 메모리 span exporter로 확인한다.

스팬: tick.publish(재생기) → tick.score(scorer) → tick.apply(FastAPI) → tick.broadcast(WebSocket)
연결: 시각 표지(mark) 메시지의 헤더 `traceparent`. 거래 · 경보 메시지에는 헤더가 없다.
"""
import asyncio
import contextlib
import time

import pandas as pd
import pytest
from fastapi.testclient import TestClient
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from whiteeye_be import tracing
from whiteeye_be.api import create_app
from whiteeye_be.bus import MemoryBus
from whiteeye_be.config import Settings
from whiteeye_be.stream import (Publisher, alerts_topic, publish_window, run_receiver, run_scorer, scores_by_id,
                                txn_topic)

from .conftest import K

DAY = "2022-09-09"
RUN = "trace"
FOUR = ["tick.publish", "tick.score", "tick.apply", "tick.broadcast"]


@pytest.fixture
def spans(monkeypatch):
    """추적을 켜고 메모리 exporter를 단다. 끝나면 원래대로(꺼짐)."""
    monkeypatch.setenv("WHITEEYE_TRACING", "on")
    mem = InMemorySpanExporter()
    tracing.setup("whiteeye-test", exporter=mem)
    yield mem
    tracing.reset()


async def one_tick(served) -> MemoryBus:
    """보내기 → scorer → 받기(apply) → 화면 전송(on_mark)을 실제 비동기 함수로 한 틱 돌린다."""
    bus, done = MemoryBus(), asyncio.Event()

    async def on_mark(events):
        done.set()

    tasks = [asyncio.create_task(run_scorer(bus, scores_by_id(served), RUN)),
             asyncio.create_task(run_receiver(bus, lambda m: [], RUN, on_mark=on_mark))]
    await asyncio.sleep(0.05)                       # 소비자가 끝 위치를 잡은 뒤 보냄
    await publish_window(bus, Publisher(served), RUN, "L1", DAY,
                         pd.Timestamp(f"{DAY} 12:00"), pd.Timestamp(f"{DAY} 13:00"), 7)
    await asyncio.wait_for(done.wait(), 5)
    for t in tasks:
        t.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await t
    return bus


def test_tick_trace_links_four_spans(served, spans):
    asyncio.run(one_tick(served))
    got = {s.name: s for s in spans.get_finished_spans()}
    assert set(FOUR) <= set(got)
    assert len({got[n].context.trace_id for n in FOUR}) == 1          # 한 추적
    for parent, child in zip(FOUR, FOUR[1:]):                          # 보내기 → 점수 → 반영 → 전송 순서로 이어짐
        assert got[child].parent.span_id == got[parent].context.span_id
    pub = got["tick.publish"].attributes
    assert (pub["day"], pub["t"], pub["seq"]) == (DAY, f"{DAY}T13:00:00", 7)
    assert pub["n_sent"] > 0
    assert got["tick.score"].attributes["n_in"] == pub["n_sent"]       # scorer가 받은 거래 수 = 보낸 수


def test_no_trace_headers_on_txn_messages(served, spans):
    bus = asyncio.run(one_tick(served))
    for topic in (txn_topic(RUN), alerts_topic(RUN)):
        msgs, hdrs = bus.log(topic), bus.headers(topic)
        assert len(msgs) == len(hdrs) and len(msgs) > 1
        for m, h in zip(msgs, hdrs):
            if m["kind"] == "mark":
                assert "traceparent" in h
            else:
                assert not h                                            # 거래 · 경보에는 헤더 없음
                assert "traceparent" not in m


def test_tracing_off_by_default(served, monkeypatch):
    monkeypatch.delenv("WHITEEYE_TRACING", raising=False)
    mem = InMemorySpanExporter()
    tracing.setup("whiteeye-test", exporter=mem)
    try:
        bus = asyncio.run(one_tick(served))
    finally:
        tracing.reset()
    assert mem.get_finished_spans() == ()
    assert not any(bus.headers(txn_topic(RUN))) and not any(bus.headers(alerts_topic(RUN)))


def test_tick_histogram_exemplar_links_trace(serve_dir, tmp_path, spans):
    """Grafana에서 틱 시간 그래프의 점을 누르면 그 틱의 추적으로 — OpenMetrics 응답에 trace_id exemplar"""
    s = Settings(k=K, data_dir=serve_dir, db_path=tmp_path / "reviews.sqlite", scorer_in_app=True)
    app = create_app(s, bus=MemoryBus(), start_ticker=False, start_consumers=True)
    with TestClient(app) as c:
        assert c.post("/api/replay/load", json={"day": DAY, "start": "12:00"}).status_code == 200
        deadline = time.time() + 5
        while not {"tick.apply", "tick.broadcast"} <= {x.name for x in spans.get_finished_spans()}:
            assert time.time() < deadline
            time.sleep(0.05)
        om = c.get("/metrics", headers={"Accept": "application/openmetrics-text; version=1.0.0"})
        plain = c.get("/metrics")
    assert om.headers["content-type"].startswith("application/openmetrics-text")
    trace_ids = {format(x.context.trace_id, "032x") for x in spans.get_finished_spans()}
    lines = [ln for ln in om.text.splitlines() if ln.startswith("whiteeye_tick_duration_seconds_bucket") and "trace_id" in ln]
    assert lines and any(t in ln for ln in lines for t in trace_ids)
    assert "trace_id" not in plain.text                                  # 옛 형식(Prometheus text)은 그대로
