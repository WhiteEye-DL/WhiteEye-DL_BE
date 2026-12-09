"""담당자 의견 저장 (SQLite). 다시 저장하면 새 행을 더한다 — 덮어쓰지 않는다(감사 이력)."""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, field_validator

Opinion = Literal["priority_report", "investigate", "exclude"]


class ReviewIn(BaseModel):
    tx_id: str
    opinion: Opinion
    reason: str

    @field_validator("reason")
    @classmethod
    def reason_not_blank(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("사유를 적어 주세요")
        return v.strip()


SCHEMA = """
CREATE TABLE IF NOT EXISTS reviews (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  tx_id TEXT NOT NULL, day TEXT NOT NULL, opinion TEXT NOT NULL, reason TEXT NOT NULL,
  related_tx_ids TEXT NOT NULL, visible_until TEXT NOT NULL,
  alert_received_at TEXT, created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS reviews_day ON reviews(day);
CREATE INDEX IF NOT EXISTS reviews_tx ON reviews(tx_id);
"""
COLS = ["id", "tx_id", "day", "opinion", "reason", "related_tx_ids", "visible_until",
        "alert_received_at", "created_at"]


class ReviewStore:
    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._conn() as c:
            c.executescript(SCHEMA)

    def _conn(self) -> sqlite3.Connection:
        return sqlite3.connect(self.db_path)

    @staticmethod
    def _out(row) -> dict:
        d = dict(zip(COLS, row))
        d["related_tx_ids"] = json.loads(d["related_tx_ids"])
        return d

    def add(self, r: ReviewIn, day: str, related_tx_ids: list[str], visible_until: str,
            alert_received_at: str | None) -> dict:
        now = datetime.now().isoformat(timespec="seconds")
        with self._conn() as c:
            cur = c.execute(
                "INSERT INTO reviews (tx_id, day, opinion, reason, related_tx_ids, visible_until,"
                " alert_received_at, created_at) VALUES (?,?,?,?,?,?,?,?)",
                (r.tx_id, day, r.opinion, r.reason, json.dumps(related_tx_ids), visible_until,
                 alert_received_at, now))
            row = c.execute(f"SELECT {','.join(COLS)} FROM reviews WHERE id=?", (cur.lastrowid,)).fetchone()
        return self._out(row)

    def list(self, day: str | None = None) -> list[dict]:
        q, args = f"SELECT {','.join(COLS)} FROM reviews", ()
        if day:
            q, args = q + " WHERE day=?", (day,)
        with self._conn() as c:
            return [self._out(r) for r in c.execute(q + " ORDER BY id", args)]

    def history(self, tx_id: str) -> list[dict]:
        with self._conn() as c:
            return [self._out(r) for r in c.execute(
                f"SELECT {','.join(COLS)} FROM reviews WHERE tx_id=? ORDER BY id", (tx_id,))]

    def latest(self, day: str) -> dict[str, dict]:
        out: dict[str, dict] = {}
        for r in self.list(day):
            out[r["tx_id"]] = r  # id 순이라 마지막이 최신
        return out
