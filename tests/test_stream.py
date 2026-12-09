import json

import pandas as pd
import pytest

from whiteeye_be.bus import MemoryBus
from whiteeye_be.config import Settings
from whiteeye_be.contracts import QUEUE_COLUMNS
from whiteeye_be.related import RelatedIndex
from whiteeye_be.replay import ReplayEngine
from whiteeye_be.stream import Publisher, score_messages, scores_by_id

from .conftest import K
from .pipeline import Pump

DAY = "2022-09-09"


@pytest.fixture(scope="module")
def index(served):
    return RelatedIndex(served.txns)


def new(served, index):
    e = ReplayEngine(served, index, Settings(k=K))
    return e, Pump(e, served)


def test_publish_window_order_and_mark(served):
    msgs = Publisher(served).window("L1", DAY, pd.Timestamp(f"{DAY} 12:00"), pd.Timestamp(f"{DAY} 13:00"), 7)
    txns, mark = msgs[:-1], msgs[-1]
    assert mark == {"kind": "mark", "load": "L1", "day": DAY, "t": f"{DAY}T13:00:00", "seq": 7, "n_sent": len(txns)}
    assert txns and all(m["kind"] == "txn" for m in txns)
    keys = [(m["timestamp"], int(m["tx_id"])) for m in txns]
    assert keys == sorted(keys)
    assert all(f"{DAY}T12:00:00" < m["timestamp"] <= f"{DAY}T13:00:00" for m in txns)


def test_no_label_in_messages(served):
    msgs = Publisher(served).window("L1", DAY, pd.Timestamp(DAY) - pd.Timedelta(microseconds=1),
                                    pd.Timestamp(DAY) + pd.Timedelta(days=1), 1)
    out = score_messages(msgs, scores_by_id(served))
    text = json.dumps(msgs + out, ensure_ascii=False)
    for word in ("true_label", "pattern_id", "group_id", "split"):
        assert word not in text


def test_scorer_forwards_only_scored(served):
    msgs = Publisher(served).window("L1", DAY, pd.Timestamp(f"{DAY} 00:00"), pd.Timestamp(f"{DAY} 06:00"), 1)
    scored = scores_by_id(served)
    out = score_messages(msgs, scored)
    alerts = [m for m in out if m["kind"] == "alert"]
    assert {m["tx_id"] for m in alerts} == {m["tx_id"] for m in msgs if m["kind"] == "txn" and m["tx_id"] in scored}
    assert len(alerts) < len(msgs) - 1                       # 점수 없는 거래는 빠짐
    assert out[-1] == msgs[-1]                               # mark는 맨 뒤 그대로


def test_cut_never_passes_watermark(served, index):
    e, p = new(served, index)
    p.load(DAY, "12:20")
    e.set_speed(1); e.play(); e.step(10)                     # t = 12:30, 아직 통로를 안 비움
    snap = e.snapshot()
    assert snap["t"] == f"{DAY}T12:30:00"
    assert snap["processed_until"] == f"{DAY}T12:20:00" and e.cut == pd.Timestamp(f"{DAY} 12:20")
    assert all(r["timestamp"] <= f"{DAY}T12:20:00" for r in snap["queue_top"] + snap["rule_outside_recent"])
    for r in snap["queue_top"]:
        rel = index.related(r["tx_id"], e.cut, e.settings)
        assert all(served.txns.set_index("tx_id").loc[i.tx_id, "timestamp"] <= e.cut for i in rel.items)
    p.flush()
    assert e.snapshot()["processed_until"] == f"{DAY}T12:30:00"


def test_duplicate_alert_counted_once(served, index):
    e, p = new(served, index)
    bus = p.bus
    p.load(DAY, "23:00")
    before = e.snapshot()
    for m in list(bus.log(f"{p.run_id}.alerts")):            # 같은 alert · mark를 한 번 더
        e.apply(m)
    after = e.snapshot()
    for key in ("n_rule_hits", "n_rule_in_queue", "n_rule_outside", "processed"):
        assert after[key] == before[key]


def test_stale_load_messages_ignored(served, index):
    e, p = new(served, index)
    p.load(DAY, "23:00")
    old = list(p.bus.log(f"{p.run_id}.alerts"))
    p.load("2022-09-10", "01:00")
    snap = e.snapshot()
    for m in old:
        e.apply(m)
    assert e.snapshot() == snap


def test_memory_bus_same_queue_all_speeds(served, index):
    """통과 조건 ③ — 통로를 거쳐도 속도와 상관없이 같은 확정 목록"""
    queues = []
    for speed in (1, 10, 60):
        e, p = new(served, index)
        p.load(DAY); e.set_speed(speed); e.play()
        for _ in range(200_000):
            if "closed" in p.advance(1.0):
                break
        queues.append(e.close.queue[QUEUE_COLUMNS].reset_index(drop=True).astype(str))
    assert queues[0].equals(queues[1]) and queues[1].equals(queues[2])


def test_memory_bus_close_equals_file_close(served, index):
    from whiteeye_be.close import close_day
    e, p = new(served, index)
    p.load(DAY); e.set_speed(60); e.play()
    assert p.advance(10_000) == ["closed"]
    want = close_day(served, index, DAY, Settings(k=K)).queue[QUEUE_COLUMNS].reset_index(drop=True).astype(str)
    assert e.close.queue[QUEUE_COLUMNS].reset_index(drop=True).astype(str).equals(want)


def test_memory_bus_roundtrips_json():
    bus = MemoryBus()
    bus.put("a", {"x": 1})
    bus.put("a", {"x": 2})
    assert bus.poll("a", "g1") == [{"x": 1}, {"x": 2}]
    assert bus.poll("a", "g1") == []
    assert bus.poll("a", "g2") == [{"x": 1}, {"x": 2}]      # 소비 그룹마다 따로 읽음



def test_lag_grows_while_marks_do_not_return(served, index):
    """scorer가 멈춰 mark가 안 돌아오면 처리 지연(실제 초)이 계속 커진다 — 신선도 알림의 근거"""
    e, p = new(served, index)
    p.load(DAY, "12:00")
    assert e.lag_seconds() == 0.0
    e.set_speed(10); e.play(); e.step(1)
    w = e.take_window()                                   # 보냈지만 mark가 아직 안 옴
    sent = e._sent_at[w[-1]]
    assert e.lag_seconds(now=sent + 7) == pytest.approx(7)
    for m in p.pub.window(*w):
        p.bus.put(f"{p.run_id}.transactions", m)
    p.flush()
    assert e.lag_seconds() == 0.0
