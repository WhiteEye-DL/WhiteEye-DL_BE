import random
import time

import pandas as pd
from prometheus_client import generate_latest

from whiteeye_be.audit import AuditLog, Reconciler
from whiteeye_be.reconcile import Reconciled, reconcile

DAY = "2022-09-09"


def test_reconcile_counts():
    r = reconcile({"a", "b", "c"}, {"a": 1, "b": 2}, {"a", "b", "c"})
    assert r == Reconciled(missing=1, duplicate=1, unexpected=0)


def test_reconcile_unexpected():
    assert reconcile({"a"}, {"a": 1, "z": 1}, {"a"}).unexpected == 1


def _scores():
    return pd.DataFrame({"tx_id": ["1", "2", "3"], "day": [DAY] * 3,
                         "timestamp": pd.to_datetime([f"{DAY} 01:00", f"{DAY} 02:00", f"{DAY} 05:00"])})


def alert(tx, load="L"):
    return {"kind": "alert", "load": load, "day": DAY, "tx_id": tx}


def mark(t, seq, load="L"):
    return {"kind": "mark", "load": load, "day": DAY, "t": f"{DAY}T{t}", "seq": seq, "n_sent": 0}


def test_reconciler_only_checks_up_to_watermark(tmp_path):
    rc = Reconciler(_scores(), run_id="r")
    for m in (alert("1"), mark("03:00:00", 1)):              # 05:00 거래(3)는 아직 기대하지 않음
        rc.observe(m)
    assert rc.result() == Reconciled(missing=1, duplicate=0, unexpected=0)   # 2가 안 옴
    rc.observe(alert("2")); rc.observe(alert("2"))
    assert rc.result() == Reconciled(missing=0, duplicate=1, unexpected=0)


def test_reconciler_resets_on_new_load():
    rc = Reconciler(_scores(), run_id="r")
    rc.observe(alert("1")); rc.observe(mark("03:00:00", 1))
    rc.observe(alert("1", load="M")); rc.observe(mark("01:30:00", 1, load="M"))
    assert rc.result() == Reconciled(missing=0, duplicate=0, unexpected=0)


def test_reconciler_sets_gauges():
    rc = Reconciler(_scores(), run_id="r")
    rc.observe(mark("03:00:00", 1))
    text = generate_latest(rc.registry).decode()
    assert f'whiteeye_reconcile_missing{{day="{DAY}",run_id="r"}} 2.0' in text
    assert f'whiteeye_reconcile_duplicate{{day="{DAY}",run_id="r"}} 0.0' in text


def test_reconciler_drops_previous_day_series():
    """날이 바뀌면 앞 날 시계열을 지운다 — 경보는 지금 날만, 앞 날 값은 Prometheus 기록(last_over_time)으로"""
    rc = Reconciler(_scores(), run_id="r")
    assert 'whiteeye_reconcile_missing{day="",run_id="r"} 0.0' in generate_latest(rc.registry).decode()
    rc.observe(mark("03:00:00", 1))
    text = generate_latest(rc.registry).decode()
    assert 'day=""' not in text and f'day="{DAY}"' in text
    rc.observe({"kind": "mark", "load": "N", "day": "2022-09-10", "t": "2022-09-10T01:00:00", "seq": 1, "n_sent": 0})
    text = generate_latest(rc.registry).decode()
    assert f'day="{DAY}"' not in text
    assert 'whiteeye_reconcile_missing{day="2022-09-10",run_id="r"} 0.0' in text


def _busy_day(n):
    return pd.DataFrame({"tx_id": [str(i) for i in range(n)], "day": DAY,
                         "timestamp": pd.Timestamp(DAY) + pd.to_timedelta([i * 86_000 // n for i in range(n)], unit="s")})


def test_reconciler_keeps_up_with_a_real_sized_day():
    """경보마다 그날 전체를 다시 훑으면 실제 데이터에서 밀려 Kafka가 audit를 그룹에서 뺀다(재시작 반복).
    하루 3만 건을 5초 안에 대조해야 한다."""
    scores = _busy_day(30_000)
    rc = Reconciler(scores, run_id="r")
    rc.observe(mark("12:00:00", 1))
    t0 = time.perf_counter()
    for i, tx in enumerate(scores["tx_id"]):
        rc.observe(alert(tx))
        assert time.perf_counter() - t0 < 5, f"5초 동안 {i + 1}건만 대조함"
    rc.observe(mark("23:59:59", 2))
    assert rc.result() == Reconciled(missing=0, duplicate=0, unexpected=0)


def test_reconciler_matches_plain_set_comparison_after_every_message():
    """이어서 센 값이, 매번 처음부터 집합으로 센 값과 같다(중복 · 그날 점수에 없는 거래 · 늦은 경보 · 되돌아온 mark)."""
    scores = _busy_day(40).sample(frac=1, random_state=1)
    times = scores.set_index("tx_id")["timestamp"]
    rng = random.Random(7)
    rc = Reconciler(scores, run_id="r")
    counts, until = {}, None
    for seq in range(400):
        if rng.random() < 0.2:
            t = f"{rng.randrange(24):02d}:{rng.randrange(60):02d}:00"
            rc.observe(mark(t, seq))
            until = max(filter(None, [until, pd.Timestamp(f"{DAY}T{t}")]))
        else:
            tx = str(rng.randrange(45))                  # 40~44는 점수 파일에 없음
            rc.observe(alert(tx))
            counts[tx] = counts.get(tx, 0) + 1
        expected = set(times[times <= until].index) if until is not None else set()
        plain = reconcile(expected, counts, expected)
        assert rc.result() == Reconciled(plain.missing, plain.duplicate, unexpected=len(counts.keys() - set(times.index)))
