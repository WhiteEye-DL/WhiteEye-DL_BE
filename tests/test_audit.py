import asyncio
import sqlite3

import pytest

from whiteeye_be.audit import AuditLog, run_audit
from whiteeye_be.bus import MemoryBus
from whiteeye_be.config import Settings
from whiteeye_be.related import RelatedIndex
from whiteeye_be.replay import ReplayEngine
from whiteeye_be.stream import alerts_topic, run_scorer, scores_by_id, txn_topic

from .conftest import K
from .pipeline import Pump

DAY = "2022-09-09"


@pytest.fixture(scope="module")
def index(served):
    return RelatedIndex(served.txns)


def test_audit_logs_every_alert_once(tmp_path):
    log = AuditLog(tmp_path / "audit.sqlite")
    alert = {"kind": "alert", "load": "L1", "tx_id": "42", "day": DAY}
    assert log.record("run1", alert, offset=0) is True
    assert log.record("run1", alert, offset=1) is False          # 같은 거래가 또 와도 한 줄
    log.record("run1", {"kind": "mark", "load": "L1", "seq": 1, "t": "x", "n_sent": 0, "day": DAY}, offset=2)
    rows = sqlite3.connect(tmp_path / "audit.sqlite").execute(
        "SELECT run_id, tx_id, kind, offset FROM alert_log").fetchall()
    assert rows == [("run1", "42", "alert", 0)]                  # mark는 기록하지 않음
    assert log.count("run1") == 1


def test_two_groups_read_same_alerts(served, index, tmp_path):
    """같은 alerts를 FastAPI 받는 쪽과 audit가 각자(소비 그룹 둘) 끝까지 읽는다"""
    e = ReplayEngine(served, index, Settings(k=K))
    p = Pump(e, served)
    p.load(DAY); e.set_speed(60); e.play()
    assert p.advance(10_000) == ["closed"]
    log = AuditLog(tmp_path / "audit.sqlite")
    for i, m in enumerate(p.bus.poll(alerts_topic(p.run_id), "whiteeye-audit")):
        log.record(p.run_id, m, offset=i)
    assert log.tx_ids(p.run_id) == set(e.received.rows)
    assert len(e.received.rows) > 0


def test_scorer_and_audit_tasks_over_memory_bus(served, tmp_path):
    """운영 경로(비동기 작업)로: scorer → alerts → audit"""
    async def go():
        bus, run_id = MemoryBus(), "mem"
        log = AuditLog(tmp_path / "audit.sqlite")
        tasks = [asyncio.create_task(run_scorer(bus, scores_by_id(served), run_id)),
                 asyncio.create_task(run_audit(bus, log, run_id))]
        await asyncio.sleep(0)
        scored = scores_by_id(served)
        some = [tx for tx in served.txns["tx_id"] if tx in scored][:5]
        for tx in some + ["no-score"]:
            await bus.send(txn_topic(run_id), tx, {"kind": "txn", "load": "L", "day": DAY, "tx_id": tx})
        for _ in range(50):
            await asyncio.sleep(0.01)
            if log.count(run_id) == len(some):
                break
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        return log.tx_ids(run_id), set(some)
    got, want = asyncio.run(go())
    assert got == want


def test_audit_saves_alerts_before_offset_is_committed(tmp_path):
    """Kafka offset은 mark 처리가 끝난 뒤 커밋된다. 그 전에 경보가 파일에 저장돼 있어야 죽어도 빠지지 않는다."""
    path = tmp_path / "audit.sqlite"
    log = AuditLog(path)
    for i in range(3):
        log.record("run1", {"kind": "alert", "load": "L1", "tx_id": str(i), "day": DAY}, offset=i)
    log.record("run1", {"kind": "mark", "load": "L1", "seq": 1, "t": "x", "n_sent": 3, "day": DAY}, offset=3)
    with sqlite3.connect(path) as other:                         # 다른 연결에서 보이면 저장된 것
        assert other.execute("SELECT COUNT(*) FROM alert_log").fetchone() == (3,)
