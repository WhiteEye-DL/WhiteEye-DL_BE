"""진짜 Kafka로 하루 재생. `docker compose up -d kafka` 뒤 `pytest -m kafka -q`. Kafka가 없으면 건너뜀."""
import asyncio
import socket
import time
import uuid

import pytest

from whiteeye_be.bus import KafkaBus
from whiteeye_be.close import close_day
from whiteeye_be.config import Settings
from whiteeye_be.contracts import QUEUE_COLUMNS
from whiteeye_be.related import RelatedIndex
from whiteeye_be.replay import ReplayEngine
from whiteeye_be.stream import (Publisher, alerts_topic, publish_window, run_receiver, run_scorer, scores_by_id,
                                txn_topic)

from .conftest import K, RULES_PER_DAY

BOOTSTRAP = "localhost:9092"


def kafka_up() -> bool:
    try:
        socket.create_connection(("localhost", 9092), timeout=1).close()
        return True
    except OSError:
        return False


pytestmark = [pytest.mark.kafka, pytest.mark.skipif(not kafka_up(), reason="Kafka가 안 떠 있음")]


async def replay_day(served, day, speed=60):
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
                await publish_window(bus, pub, run_id, *w)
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
    e, index, ticks = asyncio.run(replay_day(served, "2022-09-09"))
    want_ids = set(served.scores.loc[served.scores["day"] == "2022-09-09", "tx_id"])
    assert set(e.received.rows) == want_ids
    want = close_day(served, index, "2022-09-09", Settings(k=K)).queue[QUEUE_COLUMNS].reset_index(drop=True)
    assert e.close.queue[QUEUE_COLUMNS].reset_index(drop=True).astype(str).equals(want.astype(str))
    n = int((served.txns["day"] == "2022-09-09").sum())
    print(f"\n[1시간 속도] 틱 {len(ticks)}개, 거래 {n}건, 틱당 보내기 최대 {max(ticks)*1000:.0f}ms "
          f"평균 {sum(ticks)/len(ticks)*1000:.0f}ms → 초당 약 {n/len(ticks):.0f}건/틱")


def test_kafka_rule_heavy_day(served):
    """통과 조건 ① — 진짜 Kafka를 거쳐서"""
    e, _, _ = asyncio.run(replay_day(served, "2022-09-10"))
    c = e.close.counts
    assert len(e.close.queue) == K
    assert c.n_rule_in_queue + c.n_rule_outside == RULES_PER_DAY["2022-09-10"]
