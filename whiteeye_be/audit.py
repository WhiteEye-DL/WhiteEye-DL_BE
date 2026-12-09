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

from .bus import Bus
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


async def run_audit(bus: Bus, log: AuditLog, run_id: str, group: str = AUDIT_GROUP) -> None:
    async for m in bus.consume(alerts_topic(run_id), group):
        log.record(run_id, m, m.get("_offset"))


def main() -> None:
    import os

    from .bus import KafkaBus
    from .config import Settings
    from .health import heartbeat
    from .stream import txn_topic

    s = Settings.from_env()
    log = AuditLog(Path(os.environ.get("WHITEEYE_AUDIT_DB", "data/audit.sqlite")))

    async def go():
        bus = KafkaBus(s.kafka, [txn_topic(s.run_id), alerts_topic(s.run_id)])
        await bus.start()
        hb = asyncio.create_task(heartbeat("audit"))
        try:
            await run_audit(bus, log, s.run_id)
        finally:
            hb.cancel()
            await bus.stop()

    asyncio.run(go())


if __name__ == "__main__":
    main()
