import json

import pandas as pd
import pytest

import whiteeye_be.replay as replay_mod
from whiteeye_be.config import Settings
from whiteeye_be.contracts import QUEUE_COLUMNS
from whiteeye_be.related import RelatedIndex
from whiteeye_be.replay import ReplayEngine

from .conftest import K
from .pipeline import Pump

DAY = "2022-09-09"
SNAPSHOT_KEYS = {"type", "day", "t", "processed_until", "lag_seconds", "playing", "speed", "closed", "k",
                 "model_run_id", "processed", "queue_status", "queue_top", "n_rule_hits", "n_rule_in_queue",
                 "n_rule_outside", "rule_outside_recent", "n_clusters", "dropped"}


@pytest.fixture(scope="module")
def index(served):
    return RelatedIndex(served.txns)


class Driven:
    """엔진 + 메모리 통로. load · advance 뒤 통로를 다 비운다."""

    def __init__(self, served, index):
        self.e = ReplayEngine(served, index, Settings(k=K))
        self.p = Pump(self.e, served)

    def __getattr__(self, name):
        return getattr(self.e, name)

    def load(self, day, start=None):
        return self.p.load(day, start)

    def advance(self, secs):
        return self.p.advance(secs)


@pytest.fixture
def engine(served, index):
    return Driven(served, index)


def run_to_close(e, speed):
    e.load(DAY)
    e.set_speed(speed)
    e.play()
    for _ in range(200_000):
        if "closed" in e.advance(1.0):
            return
    raise AssertionError("마감에 닿지 않음")


def strip(snap, *keys):
    return {k: v for k, v in snap.items() if k not in keys}


def test_snapshot_keys_match_api(engine):
    engine.load(DAY, start="12:30")
    assert set(engine.snapshot()) == SNAPSHOT_KEYS


def test_same_final_queue_at_all_speeds(served, index):
    """통과 조건 ③"""
    queues = []
    for speed in (1, 10, 60):
        e = Driven(served, index)
        run_to_close(e, speed)
        queues.append(e.close.queue[QUEUE_COLUMNS].reset_index(drop=True).astype(str))
    assert queues[0].equals(queues[1]) and queues[1].equals(queues[2])


def test_snapshot_depends_only_on_t(served, index):
    a = Driven(served, index)
    a.load(DAY); a.set_speed(60); a.play(); a.advance(12.5)          # 12.5초 × 1시간 = 12:30
    b = Driven(served, index)
    b.load(DAY); b.set_speed(1); b.play(); b.advance(60)             # 60초 × 1분 = 01:00
    b.set_speed(60); b.advance(11.5)                                 # + 11시간 30분
    sa, sb = a.snapshot(), b.snapshot()
    assert sa["t"] == sb["t"] == "2022-09-09T12:30:00"
    assert strip(sa, "speed", "dropped") == strip(sb, "speed", "dropped")


def test_t_clamps_and_closes_once(engine, monkeypatch):
    calls = []
    real = replay_mod.close_day
    monkeypatch.setattr(replay_mod, "close_day", lambda *a, **kw: calls.append(1) or real(*a, **kw))
    engine.load(DAY); engine.set_speed(60); engine.play()
    assert engine.advance(10_000) == ["closed"]
    snap = engine.snapshot()
    assert snap["t"] == "2022-09-10T00:00:00" and snap["closed"] and not snap["playing"]
    engine.play(); engine.advance(10)
    assert len(calls) == 1


def test_play_after_close_is_noop(engine):
    run_to_close(engine, 60)
    t = engine.snapshot()["t"]
    engine.play()
    assert engine.advance(5) == []
    assert engine.snapshot()["t"] == t


def test_load_with_start_equals_played_to_same_t(served, index):
    a = Driven(served, index)
    a.load(DAY, start="12:30")
    b = Driven(served, index)
    b.load(DAY); b.set_speed(60); b.play(); b.advance(12.5)
    assert strip(a.snapshot(), "playing", "speed", "dropped") == strip(b.snapshot(), "playing", "speed", "dropped")


def test_processed_counts_txns_until_t(served, engine):
    engine.load(DAY, start="12:30")
    cut = pd.Timestamp(f"{DAY} 12:30")
    tx = served.txns
    assert engine.snapshot()["processed"] == int(((tx["day"] == DAY) & (tx["timestamp"] <= cut)).sum())


def test_provisional_then_confirmed(engine):
    engine.load(DAY, start="06:00")
    s = engine.snapshot()
    assert s["queue_status"] == "provisional" and s["n_clusters"] is None
    assert all(r["cluster_id"] is None for r in s["queue_top"])
    assert all(r["timestamp"] <= "2022-09-09T06:00:00" for r in s["queue_top"] + s["rule_outside_recent"])
    run_to_close(engine, 60)
    s = engine.snapshot()
    assert s["queue_status"] == "confirmed" and s["n_clusters"] >= 1
    assert [r["rank"] for r in s["queue_top"]] == list(range(1, K + 1))


def test_dropped_lists_only_fallen_out(engine):
    run_to_close(engine, 10)
    s = engine.snapshot()
    final = {r["tx_id"] for r in s["queue_top"]}
    assert s["dropped"] and not (set(s["dropped"]) & final)


def test_row_shape(engine):
    run_to_close(engine, 60)
    row = engine.snapshot()["queue_top"][0]
    assert set(row) == {"tx_id", "timestamp", "sender", "receiver", "amount_usd", "payment_format", "score",
                        "rank", "rule_hits", "criteria", "cluster_id", "review"}
    hit = next(r for r in engine.snapshot()["queue_top"] + engine.snapshot()["rule_outside_recent"] if r["rule_hits"])
    assert set(hit["rule_hits"][0]) == {"rule_id", "reason"}


def test_snapshot_has_no_label_keys(engine):
    run_to_close(engine, 60)
    assert "true_label" not in json.dumps(engine.snapshot(), ensure_ascii=False)


def test_bad_speed_raises(engine):
    with pytest.raises(ValueError):
        engine.set_speed(7)
