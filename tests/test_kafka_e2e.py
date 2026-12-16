"""진짜 Kafka로 하루 재생. `docker compose up -d kafka` 뒤 `pytest -m kafka -q`. Kafka가 없으면 건너뜀."""
import asyncio
import os
import socket
import subprocess
import sys
import time
import uuid
from contextlib import contextmanager
from dataclasses import replace

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from whiteeye_be.api import create_app
from whiteeye_be.audit import AuditLog, Reconciler, run_audit
from whiteeye_be.bus import KafkaBus
from whiteeye_be.close import close_day
from whiteeye_be.config import Settings
from whiteeye_be.contracts import QUEUE_COLUMNS
from whiteeye_be.related import RelatedIndex
from whiteeye_be.replay import ReplayEngine
from whiteeye_be.stream import (Publisher, alerts_topic, publish_window, run_receiver, run_scorer, scores_by_id,
                                txn_topic)

from .conftest import K, RULES_PER_DAY

BOOTSTRAP = os.environ.get("WHITEEYE_TEST_KAFKA", "localhost:9092")


def kafka_up() -> bool:
    try:
        host, port = BOOTSTRAP.rsplit(":", 1)
        socket.create_connection((host, int(port)), timeout=1).close()
        return True
    except OSError:
        return False


pytestmark = pytest.mark.kafka


@pytest.fixture(scope="module", autouse=True)
def require_kafka():
    if kafka_up():
        return
    if "WHITEEYE_TEST_KAFKA" in os.environ:
        pytest.fail(f"지정한 Kafka 브로커에 접속할 수 없습니다: {BOOTSTRAP}")
    pytest.skip("Kafka가 안 떠 있음")


async def replay_day(served, day, speed=60, duplicate_window=False):
    run_id = f"test-{uuid.uuid4().hex[:8]}"               # 테스트마다 새 토픽
    bus = KafkaBus(BOOTSTRAP, [txn_topic(run_id), alerts_topic(run_id)])
    await bus.start()
    index = RelatedIndex(served.txns)
    e = ReplayEngine(served, index, Settings(k=K))
    pub = Publisher(served)
    closed = asyncio.Event()

    async def on_mark(events):
        if "closed" in events:
            closed.set()

    tasks = [asyncio.create_task(run_scorer(bus, scores_by_id(served), run_id, group=f"{run_id}-scorer")),
             asyncio.create_task(run_receiver(bus, e.apply, run_id, on_mark=on_mark))]
    await asyncio.sleep(2)                                   # 소비자 준비
    e.load(day); e.set_speed(speed); e.play()
    tick_times = []
    try:
        while (w := e.take_window()) is not None or e.playing:
            if w:
                t0 = time.perf_counter()
                sent = await publish_window(bus, pub, run_id, *w)
                if duplicate_window and sent:
                    # Kafka의 최소 한 번 전달로 같은 창과 표지가 다시 올 수 있다.
                    await publish_window(bus, pub, run_id, *w)
                    duplicate_window = False
                await bus.flush()
                tick_times.append(time.perf_counter() - t0)
            e.step(1.0)
        await asyncio.wait_for(closed.wait(), timeout=60)
    finally:
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await bus.stop()
    return e, index, tick_times


def test_kafka_full_day_matches_scores(served):
    e, index, ticks = asyncio.run(replay_day(served, "2022-09-09", duplicate_window=True))
    want_ids = set(served.scores.loc[served.scores["day"] == "2022-09-09", "tx_id"])
    assert set(e.received.rows) == want_ids
    want = close_day(served, index, "2022-09-09", Settings(k=K)).queue[QUEUE_COLUMNS].reset_index(drop=True)
    assert e.close.queue[QUEUE_COLUMNS].reset_index(drop=True).astype(str).equals(want.astype(str))
    n = int((served.txns["day"] == "2022-09-09").sum())
    assert e.processed() == n
    print(f"\n[1시간 속도] 틱 {len(ticks)}개, 거래 {n}건, 틱당 보내기 최대 {max(ticks)*1000:.0f}ms "
          f"평균 {sum(ticks)/len(ticks)*1000:.0f}ms → 초당 약 {n/len(ticks):.0f}건/틱")


def test_kafka_rule_heavy_day(served):
    """통과 조건 ① — 진짜 Kafka를 거쳐서"""
    e, _, _ = asyncio.run(replay_day(served, "2022-09-10"))
    c = e.close.counts
    assert len(e.close.queue) == K
    assert c.n_rule_in_queue + c.n_rule_outside == RULES_PER_DAY["2022-09-10"]

@contextmanager
def scorer_process(settings, work):
    env = {
        **os.environ,
        "WHITEEYE_DATA_DIR": str(settings.data_dir),
        "WHITEEYE_KAFKA": settings.kafka,
        "WHITEEYE_RUN_ID": settings.run_id,
        "TEMP": str(work),
        "TMP": str(work),
        "TMPDIR": str(work),
        "PYTHONUNBUFFERED": "1",
    }
    with (work / f"scorer-{settings.run_id}.log").open("ab") as log:
        process = subprocess.Popen(
            [sys.executable, "-m", "whiteeye_be.scorer"],
            env=env, stdout=log, stderr=subprocess.STDOUT,
        )
        try:
            yield process
        finally:
            if process.poll() is None:
                process.kill()
            process.wait(timeout=10)


@contextmanager
def recovery_app(served, settings_k20, work):
    settings = replace(
        settings_k20, kafka=BOOTSTRAP, run_id=f"recovery-{uuid.uuid4().hex}",
        db_path=work / "reviews.sqlite", tick_seconds=0.25,
    )
    audit_log = AuditLog(work / "audit.sqlite")
    reconcile = Reconciler(served.scores, settings.run_id)
    app = create_app(settings)

    async def audit():
        bus = KafkaBus(settings.kafka, [alerts_topic(settings.run_id)])
        await bus.start()
        try:
            await run_audit(bus, audit_log, settings.run_id,
                            group=f"{settings.run_id}-audit", reconciler=reconcile)
        finally:
            await bus.stop()

    with TestClient(app) as client:
        task = client.portal.start_task_soon(audit)
        try:
            yield client, settings, audit_log, reconcile
        finally:
            task.cancel()


DAY = "2022-09-09"
NOON = f"{DAY}T12:00:00"
DAY_END = "2022-09-10T00:00:00"


def play_day(client, start=None, speed=60):
    response = client.post("/api/replay/load", json={"day": DAY, "start": start})
    assert response.status_code == 200, response.text
    assert client.post("/api/replay/speed", json={"minutes_per_sec": speed}).status_code == 200
    assert client.post("/api/replay/play").status_code == 200


def wait_snapshot(client, condition, description, timeout=60):
    deadline = time.monotonic() + timeout
    while True:
        response = client.get("/api/replay/state")
        assert response.status_code == 200, response.text
        snapshot = response.json()
        if condition(snapshot):
            return snapshot
        if time.monotonic() >= deadline:
            pytest.fail(f"{description} 대기 시간 초과: "
                        f"t={snapshot['t']}, processed_until={snapshot['processed_until']}, "
                        f"lag_seconds={snapshot['lag_seconds']}")
        time.sleep(0.15)


def collect_close(client, settings, audit_log, reconcile):
    wait_snapshot(client, lambda s: s["closed"], "하루 마감")
    # audit가 독립 소비자라 API 마감 이후에도 마지막 mark를 처리 중일 수 있다.
    wait_snapshot(client, lambda _: reconcile.watermark == pd.Timestamp(DAY_END), "감사 로그 마감")
    result = client.get(f"/api/days/{DAY}/queue")
    assert result.status_code == 200, result.text
    metrics = client.get("/metrics").text
    assert f'whiteeye_close_mismatch{{day="{DAY}"}} 0.0' in metrics
    assert reconcile.registry.get_sample_value(
        "whiteeye_reconcile_missing", {"run_id": settings.run_id, "day": DAY},
    ) == 0
    return result.json()["items"], audit_log.tx_ids(settings.run_id)


def test_scorer_restart_same_queue(served, settings_k20, tmp_path):
    with recovery_app(served, settings_k20, tmp_path) as run:
        client, settings, _, _ = run
        with scorer_process(settings, tmp_path):
            play_day(client)
            normal_queue, normal_audit = collect_close(*run)
    with recovery_app(served, settings_k20, tmp_path) as run:
        client, settings, _, _ = run
        with scorer_process(settings, tmp_path) as scorer:
            play_day(client)
            wait_snapshot(client, lambda s: s["processed_until"] >= NOON, "정오 처리")
            scorer.kill()
            scorer.wait(timeout=10)
            time.sleep(10)
        with scorer_process(settings, tmp_path):
            recovered_queue, recovered_audit = collect_close(*run)

    expected = set(served.scores.loc[served.scores["day"] == DAY, "tx_id"])
    assert normal_audit == recovered_audit == expected
    assert len(normal_queue) == K
    assert recovered_queue == normal_queue


def test_watermark_holds_while_scorer_down(served, settings_k20, tmp_path):
    with recovery_app(served, settings_k20, tmp_path) as (client, settings, _, _):
        with scorer_process(settings, tmp_path) as scorer:
            play_day(client, start="11:45", speed=10)
            wait_snapshot(client, lambda s: s["processed_until"] >= NOON, "정오 처리")
            scorer.kill()
            scorer.wait(timeout=10)
            stuck = wait_snapshot(client, lambda s: s["lag_seconds"] >= 2, "scorer 중단 감지")
            later = wait_snapshot(client, lambda s: s["t"] > stuck["t"], "중단 중 재생 시각 진행")
            cutoff = stuck["processed_until"]
            assert later["processed_until"] == cutoff < later["t"]
            assert later["queue_top"]
            with client.websocket_connect("/ws/replay") as ws:
                snapshot = ws.receive_json()
            assert snapshot["processed_until"] == cutoff
            assert all(row["timestamp"] <= cutoff for row in snapshot["queue_top"] + snapshot["rule_outside_recent"])

            anchor = later["queue_top"][0]["tx_id"]
            response = client.get(f"/api/transactions/{anchor}/related")
            assert response.status_code == 200, response.text
            evidence = response.json()
            assert evidence["visible_until"] == cutoff
            assert all(item["row"]["timestamp"] <= cutoff for item in evidence["related"])

            future = served.txns.loc[
                served.txns["timestamp"].between(pd.Timestamp(cutoff), pd.Timestamp(later["t"]), inclusive="right")
            ].iloc[0]["tx_id"]
            assert client.get(f"/api/transactions/{future}/related").status_code == 404
            metrics = client.get("/metrics").text
            for route in ("snapshot", "related"):
                assert f'whiteeye_future_leak_total{{day="{DAY}",route="{route}"}} 0.0' in metrics
