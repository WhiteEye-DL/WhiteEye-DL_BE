"""audit 소비자 — alerts를 소비 그룹 `whiteeye-audit`로 따로 읽어 SQLite `alert_log`에 쌓는다.

같은 경보 흐름을 scorer · FastAPI와 별개로 읽는다는 것이 Kafka를 쓰는 이유(서비스끼리 떼어 놓기)이고,
경보 기록 보관은 특금법 기록 보관 의무와 이어지는 설명거리다. (run_id, tx_id) 고유 키라 중복은 한 줄.

python -m whiteeye_be.audit
"""
from __future__ import annotations

import asyncio
import sqlite3
from datetime import datetime
from pathlib import Path

import pandas as pd
from prometheus_client import CollectorRegistry, Gauge

from .bus import Bus
from .reconcile import Reconciled, reconcile
from .stream import alerts_topic

AUDIT_GROUP = "whiteeye-audit"
SCHEMA = """
CREATE TABLE IF NOT EXISTS alert_log (
  run_id TEXT NOT NULL, tx_id TEXT NOT NULL, kind TEXT NOT NULL, offset INTEGER,
  day TEXT, load TEXT, received_at TEXT NOT NULL,
  PRIMARY KEY (run_id, tx_id)
);
"""


class AuditLog:
    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.db_path) as c:
            c.executescript(SCHEMA)

    def record(self, run_id: str, msg: dict, offset: int | None) -> bool:
        """alert면 한 줄 쌓고 True, 이미 있거나 mark면 False"""
        if msg.get("kind") != "alert":
            return False
        with sqlite3.connect(self.db_path) as c:
            cur = c.execute(
                "INSERT OR IGNORE INTO alert_log (run_id, tx_id, kind, offset, day, load, received_at)"
                " VALUES (?,?,?,?,?,?,?)",
                (run_id, msg["tx_id"], "alert", offset, msg.get("day"), msg.get("load"),
                 datetime.now().isoformat(timespec="milliseconds")))
            return cur.rowcount == 1

    def count(self, run_id: str) -> int:
        with sqlite3.connect(self.db_path) as c:
            return c.execute("SELECT COUNT(*) FROM alert_log WHERE run_id=?", (run_id,)).fetchone()[0]

    def tx_ids(self, run_id: str) -> set[str]:
        with sqlite3.connect(self.db_path) as c:
            return {r[0] for r in c.execute("SELECT tx_id FROM alert_log WHERE run_id=?", (run_id,))}


class Reconciler:
    """audit가 alerts를 따로 읽으며 정합성을 대조한다 → `whiteeye_reconcile_*` 지표 (:9101/metrics).

    기대 = 점수 파일의 그날 행 중 받은 mark(watermark)까지. 보낸 것 = 기대와 같다고 본다
    (scorer가 점수 있는 거래만 넘기므로 — transactions까지 읽지 않음).
    재생을 새로 load하면(load 값이 바뀌면) 처음부터 센다.
    """

    def __init__(self, scores: pd.DataFrame, run_id: str):
        self.run_id = run_id
        self._by_day = {d: g[["tx_id", "timestamp"]].sort_values("timestamp") for d, g in scores.groupby("day")}
        self.registry = CollectorRegistry()
        self.g_missing = Gauge("whiteeye_reconcile_missing", "기대했는데 안 온 경보 수", ["run_id"], registry=self.registry)
        self.g_duplicate = Gauge("whiteeye_reconcile_duplicate", "2번 이상 온 경보 수", ["run_id"], registry=self.registry)
        self.g_unexpected = Gauge("whiteeye_reconcile_unexpected", "기대하지 않은 경보 수", ["run_id"],
                                  registry=self.registry)
        self._reset(None, None)
        self._publish()

    def _reset(self, load, day):
        self.load, self.day = load, day
        self.counts: dict[str, int] = {}
        self.watermark: pd.Timestamp | None = None

    def observe(self, msg: dict) -> None:
        if msg.get("load") != self.load:
            self._reset(msg.get("load"), msg.get("day"))
        if msg.get("kind") == "alert":
            self.counts[msg["tx_id"]] = self.counts.get(msg["tx_id"], 0) + 1
        elif msg.get("kind") == "mark":
            t = pd.Timestamp(msg["t"])
            self.watermark = t if self.watermark is None else max(self.watermark, t)
        self._publish()

    def expected(self) -> set[str]:
        g = self._by_day.get(self.day)
        if g is None or self.watermark is None:
            return set()
        return set(g.loc[g["timestamp"] <= self.watermark, "tx_id"])

    def result(self) -> Reconciled:
        exp = self.expected()
        # watermark 뒤에 이미 받은 경보(다음 mark 전)는 「기대 밖」으로 세지 않는다
        seen = {tx: n for tx, n in self.counts.items() if tx in exp} if self.watermark is not None else {}
        r = reconcile(exp, seen, exp)
        extra = len([tx for tx in self.counts if tx not in exp and tx not in self._all_day()])
        return Reconciled(r.missing, sum(1 for n in self.counts.values() if n >= 2), extra)

    def _all_day(self) -> set[str]:
        g = self._by_day.get(self.day)
        return set() if g is None else set(g["tx_id"])

    def _publish(self) -> None:
        r = self.result()
        self.g_missing.labels(run_id=self.run_id).set(r.missing)
        self.g_duplicate.labels(run_id=self.run_id).set(r.duplicate)
        self.g_unexpected.labels(run_id=self.run_id).set(r.unexpected)


async def run_audit(bus: Bus, log: AuditLog, run_id: str, group: str = AUDIT_GROUP,
                    reconciler: Reconciler | None = None) -> None:
    async for m in bus.consume(alerts_topic(run_id), group):
        log.record(run_id, m, m.get("_offset"))
        if reconciler is not None:
            reconciler.observe(m)


def main() -> None:
    import os

    from .bus import KafkaBus
    from .config import Settings
    from .health import heartbeat
    from .stream import txn_topic

    from prometheus_client import start_http_server

    from .contracts import load_serving

    s = Settings.from_env()
    log = AuditLog(Path(os.environ.get("WHITEEYE_AUDIT_DB", "data/audit.sqlite")))
    rc = Reconciler(load_serving(s.data_dir).scores, s.run_id)
    start_http_server(int(os.environ.get("WHITEEYE_AUDIT_METRICS_PORT", 9101)), registry=rc.registry)

    async def go():
        bus = KafkaBus(s.kafka, [txn_topic(s.run_id), alerts_topic(s.run_id)])
        await bus.start()
        hb = asyncio.create_task(heartbeat("audit"))
        try:
            await run_audit(bus, log, s.run_id, reconciler=rc)
        finally:
            hb.cancel()
            await bus.stop()

    asyncio.run(go())


if __name__ == "__main__":
    main()
