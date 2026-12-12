"""재생 통로 부하 측정 — 보내기 → Kafka → scorer → 받기 (docs/운영기록.md의 개선 사례용).

엔진 · 빌드 없이 통로만 잰다. 1초마다 (속도 × 1초)만큼의 창을 보내고, 틱마다
처리 지연(아직 mark가 안 돌아온 가장 오래된 창을 보낸 뒤 흐른 실제 초)을 잰다 — 운영 지표와 같은 정의.

    docker compose up -d --wait kafka
    python -m whiteeye_be.fake_data --out data/bench_inputs --seed 7 --background 100000
    python scripts/bench_pipeline.py --inputs data/bench_inputs --day 2022-09-09 --speed 60

추적 비용(Task 6i)을 잴 때는 WHITEEYE_TRACING=on · OTEL_EXPORTER_OTLP_ENDPOINT=http://<tempo>:4318 을 주고 같은 명령을 돌린다.
"""
from __future__ import annotations

import argparse
import asyncio
import multiprocessing as mp
import statistics
import time
import uuid
from pathlib import Path

import pandas as pd

from whiteeye_be import tracing
from whiteeye_be.build import usd_rates
from whiteeye_be.bus import KafkaBus
from whiteeye_be.config import SPEEDS
from whiteeye_be.contracts import Serving, day_of
from whiteeye_be.stream import Publisher, Received, alerts_topic, publish_window, run_scorer, txn_topic


def load(inputs: Path) -> tuple[Serving, dict[str, dict]]:
    raw = pd.read_parquet(inputs / "raw.parquet")
    scores = pd.read_parquet(inputs / "scores.parquet")
    rates = usd_rates(raw)
    raw["amount_usd"] = raw["amount_paid"] * raw["payment_currency"].map(rates)
    raw["day"] = day_of(raw["timestamp"])
    s = Serving(txns=raw, scores=scores, rule_hits=pd.DataFrame(), close_queue=pd.DataFrame(),
                minutes=pd.DataFrame(), model_cards=[])
    scored = {tx: {"tx_id": tx, "day": d, "score": float(sc)}
              for tx, d, sc in scores[["tx_id", "day", "score"]].itertuples(index=False)}
    return s, scored


def scorer_process(inputs: Path, run_id: str, bootstrap: str) -> None:
    """compose처럼 scorer는 별도 프로세스 (같은 프로세스면 CPU를 나눠 써서 보내기가 느려 보임)"""
    _, scored = load(inputs)
    tracing.setup("whiteeye-scorer")

    async def go():
        bus = KafkaBus(bootstrap, [txn_topic(run_id), alerts_topic(run_id)])
        await bus.start()
        await run_scorer(bus, scored, run_id, group=f"{run_id}-scorer")

    asyncio.run(go())


async def bench(serving, scored, day, speed, bootstrap, label, inputs):
    run_id = f"bench-{uuid.uuid4().hex[:6]}"
    bus = KafkaBus(bootstrap, [txn_topic(run_id), alerts_topic(run_id)])
    await bus.start()
    proc = mp.Process(target=scorer_process, args=(inputs, run_id, bootstrap), daemon=True)
    proc.start()
    pub = Publisher(serving)
    rec, sent_at, acked = Received(), {}, [0]

    async def receive():
        async for m in bus.consume(alerts_topic(run_id), None):
            rec.apply(m)
            if m["kind"] == "mark":
                acked[0] = max(acked[0], m["seq"])

    tasks = [asyncio.create_task(receive())]
    await asyncio.sleep(8)                                   # scorer 프로세스가 데이터 읽고 붙을 때까지
    start, end = pd.Timestamp(day), pd.Timestamp(day) + pd.Timedelta(days=1)
    t_prev, t, seq = start - pd.Timedelta(microseconds=1), start, 0
    step = pd.Timedelta(seconds=SPEEDS[speed])
    lags, pubs, n_sent = [], [], 0
    t_begin = time.perf_counter()
    while True:
        tick = time.perf_counter()
        pend = [s for s in sent_at if s > acked[0]]
        lags.append(time.time() - sent_at[min(pend)] if pend else 0.0)
        if t_prev < end:
            seq += 1
            sent_at[seq] = time.time()
            p0 = time.perf_counter()
            n_sent += await publish_window(bus, pub, run_id, "bench", day, t_prev, t, seq)
            await bus.flush()
            pubs.append(time.perf_counter() - p0)
            t_prev, t = t, min(t + step, end)
        elif acked[0] >= seq:
            break
        await asyncio.sleep(max(0.0, 1.0 - (time.perf_counter() - tick)))
    wall = time.perf_counter() - t_begin
    for x in tasks:
        x.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    await bus.stop()
    proc.terminate()
    ok = sum(1 for x in lags if x <= 5) / len(lags)
    p95 = statistics.quantiles(pubs, n=20)[18] if len(pubs) >= 20 else max(pubs)
    print(f"| {label} | {n_sent} | {wall:.1f} | {n_sent / wall:,.0f} | {max(lags):.1f} | {ok:.0%} | "
          f"{p95 * 1000:,.0f} | {len(rec.rows)} |")
    return n_sent, len(rec.rows)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--inputs", type=Path, required=True)
    ap.add_argument("--day", default="2022-09-09")
    ap.add_argument("--speed", type=int, default=60)
    ap.add_argument("--kafka", default="localhost:9092")
    ap.add_argument("--label", default="")
    a = ap.parse_args()
    tracing.setup("whiteeye-api")
    serving, scored = load(a.inputs)
    n = int((serving.txns["day"] == a.day).sum())
    print(f"거래 {n:,}건/일 · 속도 1초={a.speed}분 · 파티션 1")
    print("| 조건 | 보낸 거래 | 걸린 실제 초 | 초당 처리 | 지연 최대(초) | 신선도(지연≤5초 틱 비율) | 보내기 p95(ms) | 받은 경보 |")
    print("|---|---|---|---|---|---|---|---|")
    asyncio.run(bench(serving, scored, a.day, a.speed, a.kafka, a.label or f"speed {a.speed}", a.inputs))


if __name__ == "__main__":
    main()
