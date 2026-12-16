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
from .reconcile import Reconciled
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
    """경보 기록. 연결 하나를 계속 쓰고 **mark마다 한 번** 저장을 확정한다 — 경보마다 확정하면 실제 데이터에서 밀린다.
    Kafka offset은 mark 처리 뒤에 커밋되므로(bus.py), 확정 전에 죽으면 마지막 mark 뒤부터 다시 받는다."""

    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._c = sqlite3.connect(self.db_path, check_same_thread=False)
        self._c.executescript(SCHEMA)

    def record(self, run_id: str, msg: dict, offset: int | None) -> bool:
        """alert면 한 줄 쌓고 True, 이미 있거나 mark면 False. mark면 그때까지 쌓은 줄을 확정한다."""
        if msg.get("kind") != "alert":
            self._c.commit()
            return False
        cur = self._c.execute(
            "INSERT OR IGNORE INTO alert_log (run_id, tx_id, kind, offset, day, load, received_at)"
            " VALUES (?,?,?,?,?,?,?)",
            (run_id, msg["tx_id"], "alert", offset, msg.get("day"), msg.get("load"),
             datetime.now().isoformat(timespec="milliseconds")))
        return cur.rowcount == 1

    def count(self, run_id: str) -> int:
        return self._c.execute("SELECT COUNT(*) FROM alert_log WHERE run_id=?", (run_id,)).fetchone()[0]

    def tx_ids(self, run_id: str) -> set[str]:
        return {r[0] for r in self._c.execute("SELECT tx_id FROM alert_log WHERE run_id=?", (run_id,))}


class Reconciler:
    """audit가 alerts를 따로 읽으며 정합성을 대조한다 → `whiteeye_reconcile_*{run_id, day}` 지표 (:9101/metrics).

    기대 = 점수 파일의 그날 행 중 받은 mark(watermark)까지. 보낸 것 = 기대와 같다고 본다
    (scorer가 점수 있는 거래만 넘기므로 — transactions까지 읽지 않음).
    재생을 새로 load하면(load 값이 바뀌면) 처음부터 센다.

    경보마다 그날 전체를 다시 훑지 않고 이어서 센다. 그날 거래를 시각 순으로 두면 「기대」는 앞에서부터
    `_n_expected`건이고, 그중 받은 수(`_n_matched`)만 들고 있으면 누락 = 기대 - 받은 것이다.
    """

    def __init__(self, scores: pd.DataFrame, run_id: str):
        self.run_id = run_id
        self._by_day = {}
        for d, g in scores.groupby("day"):
            g = g.sort_values("timestamp")
            self._by_day[d] = (g["timestamp"].reset_index(drop=True), {tx: i for i, tx in enumerate(g["tx_id"])})
        self.registry = CollectorRegistry()
        self.g_missing = Gauge("whiteeye_reconcile_missing", "기대했는데 안 온 경보 수", ["run_id", "day"], registry=self.registry)
        self.g_duplicate = Gauge("whiteeye_reconcile_duplicate", "2번 이상 온 경보 수", ["run_id", "day"], registry=self.registry)
        self.g_unexpected = Gauge("whiteeye_reconcile_unexpected", "기대하지 않은 경보 수", ["run_id", "day"],
                                  registry=self.registry)
        self._label: str | None = None
        self._reset(None, None)
        self._publish()

    def _reset(self, load, day):
        self.load, self.day = load, day
        self.counts: dict[str, int] = {}
        self.watermark: pd.Timestamp | None = None
        self._times, self._pos = self._by_day.get(day, (pd.Series(dtype="datetime64[ns]"), {}))
        self._received = bytearray(len(self._pos))     # 시각 순 자리마다 받았으면 1
        self._n_expected = self._n_matched = self._n_duplicate = self._n_unexpected = 0

    def observe(self, msg: dict) -> None:
        if msg.get("load") != self.load:
            self._reset(msg.get("load"), msg.get("day"))
        if msg.get("kind") == "alert":
            self._alert(msg["tx_id"])
        elif msg.get("kind") == "mark":
            self._mark(pd.Timestamp(msg["t"]))
        self._publish()

    def _alert(self, tx_id: str) -> None:
        n = self.counts[tx_id] = self.counts.get(tx_id, 0) + 1
        if n > 1:
            self._n_duplicate += n == 2
            return
        pos = self._pos.get(tx_id)
        if pos is None:
            self._n_unexpected += 1
            return
        self._received[pos] = 1
        # watermark 뒤에 이미 받은 경보(다음 mark 전)는 「기대 밖」으로 세지 않는다 — mark가 오면 _mark에서 센다
        self._n_matched += pos < self._n_expected

    def _mark(self, t: pd.Timestamp) -> None:
        if self.watermark is not None and t <= self.watermark:
            return
        self.watermark = t
        n = int(self._times.searchsorted(t, side="right"))
        self._n_matched += sum(self._received[self._n_expected:n])
        self._n_expected = n

    def result(self) -> Reconciled:
        return Reconciled(self._n_expected - self._n_matched, self._n_duplicate, self._n_unexpected)

    def _publish(self) -> None:
        """지금 재생하는 날의 값만 내보낸다. 날이 바뀌면 앞 날의 시계열을 지워서 경보(`max(...)`)는 지금 날만 보고,
        날짜별 마감 점검은 Prometheus에 남은 앞 날의 마지막 값(`last_over_time`)으로 읽는다."""
        label = self.day or ""
        gauges = (self.g_missing, self.g_duplicate, self.g_unexpected)
        if self._label is not None and self._label != label:
            for g in gauges:
                g.remove(self.run_id, self._label)
        self._label = label
        r = self.result()
        for g, v in zip(gauges, (r.missing, r.duplicate, r.unexpected)):
            g.labels(run_id=self.run_id, day=label).set(v)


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
