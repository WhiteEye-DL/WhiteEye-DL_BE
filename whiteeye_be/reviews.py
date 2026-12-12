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
    by: str | None = None   # 의견 작성자. 보고서 검토자가 될 수 없다(업무규정 제82조 제2항). 인증 없이 이름만(시연 범위)

    @field_validator("by")
    @classmethod
    def by_not_blank(cls, v: str | None) -> str | None:
        if v is not None and not v.strip():
            raise ValueError("작성자 이름이 비어 있습니다(안 보내려면 칸을 빼 주세요)")
        return v.strip() if v is not None else None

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
CREATE TABLE IF NOT EXISTS compliance_days (
  day TEXT NOT NULL, is_sample INTEGER NOT NULL, closed_at REAL NOT NULL,
  PRIMARY KEY (day, is_sample)
);
CREATE TABLE IF NOT EXISTS compliance_alerts (
  day TEXT NOT NULL, is_sample INTEGER NOT NULL, tx_id TEXT NOT NULL,
  rule_ids TEXT NOT NULL, in_queue INTEGER NOT NULL,
  PRIMARY KEY (day, is_sample, tx_id)
);
"""
COLS = ["id", "tx_id", "day", "opinion", "reason", "related_tx_ids", "visible_until",
        "alert_received_at", "created_at", "by_name"]


class ReviewStore:
    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._conn() as c:
            c.executescript(SCHEMA)
            c.execute("BEGIN IMMEDIATE")
            existing = {row[1] for row in c.execute("PRAGMA table_info(reviews)")}
            for column, definition in {
                "rule_ids": "TEXT NOT NULL DEFAULT '[]'",
                "in_queue": "INTEGER",
                "is_sample": "INTEGER NOT NULL DEFAULT 0",
                "by_name": "TEXT",   # 의견 작성자(by). 예전 행은 NULL
            }.items():
                if column not in existing:
                    c.execute(f"ALTER TABLE reviews ADD COLUMN {column} {definition}")

    def _conn(self) -> sqlite3.Connection:
        return sqlite3.connect(self.db_path)

    @staticmethod
    def _out(row) -> dict:
        d = dict(zip(COLS, row))
        d["related_tx_ids"] = json.loads(d["related_tx_ids"])
        d["by"] = d.pop("by_name")
        return d

    def add(self, r: ReviewIn, day: str, related_tx_ids: list[str], visible_until: str,
            alert_received_at: str | None, *, rule_ids: list[str] | None = None,
            in_queue: bool | None = None) -> dict:
        now = datetime.now().isoformat(timespec="seconds")
        with self._conn() as c:
            cur = c.execute(
                "INSERT INTO reviews (tx_id, day, opinion, reason, related_tx_ids, visible_until,"
                " alert_received_at, created_at, rule_ids, in_queue, by_name) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (r.tx_id, day, r.opinion, r.reason, json.dumps(related_tx_ids), visible_until,
                 alert_received_at, now, json.dumps(rule_ids or []), in_queue, r.by))
            row = c.execute(f"SELECT {','.join(COLS)} FROM reviews WHERE id=?", (cur.lastrowid,)).fetchone()
        return self._out(row)

    def list(self, day: str | None = None) -> list[dict]:
        q, args = f"SELECT {','.join(COLS)} FROM reviews WHERE is_sample=0", ()
        if day:
            q, args = q + " AND day=?", (day,)
        with self._conn() as c:
            return [self._out(r) for r in c.execute(q + " ORDER BY id", args)]

    def history(self, tx_id: str) -> list[dict]:
        with self._conn() as c:
            return [self._out(r) for r in c.execute(
                f"SELECT {','.join(COLS)} FROM reviews WHERE tx_id=? AND is_sample=0 ORDER BY id", (tx_id,))]

    def latest(self, day: str) -> dict[str, dict]:
        out: dict[str, dict] = {}
        for r in self.list(day):
            out[r["tx_id"]] = r  # id 순이라 마지막이 최신
        return out

    @staticmethod
    def _capture_day(c, day: str, alerts: list[tuple[str, list[str], bool]], sample: bool) -> None:
        c.execute("INSERT OR REPLACE INTO compliance_days VALUES (?,?,?)", (day, sample, datetime.now().timestamp()))
        c.execute("DELETE FROM compliance_alerts WHERE day=? AND is_sample=?", (day, sample))
        c.executemany("INSERT INTO compliance_alerts VALUES (?,?,?,?,?)",
                      [(day, sample, tx_id, json.dumps(rule_ids), in_queue)
                       for tx_id, rule_ids, in_queue in alerts])

    def capture_day(self, day: str, alerts: list[tuple[str, list[str], bool]]) -> None:
        """마감 때 목록 안과 목록 밖 규칙 경보를 같은 트랜잭션으로 기록한다."""
        with self._conn() as c:
            self._capture_day(c, day, alerts, False)

    def replace_samples(self, days: dict[str, list[tuple[str, list[str], bool]]], reviews: list[tuple]) -> None:
        """예시 데이터만 교체한다. 검토 이력과 실제 마감 상태는 별도로 보존한다."""
        with self._conn() as c:
            c.execute("DELETE FROM reviews WHERE is_sample=1")
            c.execute("DELETE FROM compliance_days WHERE is_sample=1")
            c.execute("DELETE FROM compliance_alerts WHERE is_sample=1")
            for day, alerts in days.items():
                self._capture_day(c, day, alerts, True)
            c.executemany(
                "INSERT INTO reviews (tx_id, day, opinion, reason, related_tx_ids, visible_until,"
                " alert_received_at, created_at, rule_ids, in_queue, is_sample)"
                " VALUES (?,?,?,?,'[]',?,?,?,?,?,1)", reviews,
            )

    def compliance_snapshot(self) -> tuple[list, list, list]:
        with self._conn() as c:
            c.row_factory = sqlite3.Row
            c.execute("BEGIN")
            days = c.execute("SELECT day, is_sample, closed_at FROM compliance_days").fetchall()
            alerts = c.execute("SELECT * FROM compliance_alerts").fetchall()
            reviews = c.execute(
                "SELECT day, is_sample, tx_id, opinion, reason, rule_ids, in_queue, "
                "alert_received_at, created_at FROM reviews ORDER BY id",
            ).fetchall()
        return days, alerts, reviews
