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
    assert 'whiteeye_reconcile_missing{run_id="r"} 2.0' in text
    assert 'whiteeye_reconcile_duplicate{run_id="r"} 0.0' in text
