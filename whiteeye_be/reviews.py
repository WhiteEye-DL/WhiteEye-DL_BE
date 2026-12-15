"""담당자 의견 저장 (SQLite). 다시 저장하면 새 행을 더한다 — 덮어쓰지 않는다(감사 이력).

시야(`view_bank`)가 다르면 담당자가 본 사실이 달라서, 의견과 마감 기록을 시야와 함께 저장하고 같은 시야끼리만 읽는다
(전체 시야는 NULL). 시야 칸이 없던 때 저장한 행은 전체 시야로 본다."""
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
"""
# 마감 기록은 하루 · 시야마다 하나. NULL끼리는 기본 키로 중복을 못 막아 IFNULL 색인을 쓴다.
COMPLIANCE = {
    "compliance_days": ("day TEXT NOT NULL, is_sample INTEGER NOT NULL, closed_at REAL NOT NULL",
                        "day, is_sample"),
    "compliance_alerts": ("day TEXT NOT NULL, is_sample INTEGER NOT NULL, tx_id TEXT NOT NULL,"
                          " rule_ids TEXT NOT NULL, in_queue INTEGER NOT NULL", "day, is_sample, tx_id"),
}
COLS = ["id", "tx_id", "day", "opinion", "reason", "related_tx_ids", "visible_until",
        "alert_received_at", "created_at", "by_name"]


def _ensure_compliance(c: sqlite3.Connection) -> None:
    """마감 기록 표를 만든다. 예전 표는 기본 키에 시야가 없어서 새 표로 옮긴다(예전 행은 전체 시야)."""
    for table, (columns, key) in COMPLIANCE.items():
        existing = {row[1] for row in c.execute(f"PRAGMA table_info({table})")}
        old = bool(existing) and "view_bank" not in existing
        if old:
            c.execute(f"ALTER TABLE {table} RENAME TO {table}_old")
        c.execute(f"CREATE TABLE IF NOT EXISTS {table} ({columns}, view_bank TEXT)")
        if old:
            c.execute(f"INSERT INTO {table} SELECT *, NULL FROM {table}_old")
            c.execute(f"DROP TABLE {table}_old")
        c.execute(f"CREATE UNIQUE INDEX IF NOT EXISTS {table}_key ON {table}({key}, IFNULL(view_bank, ''))")


class ReviewStore:
    """`view_bank` 시야의 의견 · 마감 기록만 읽고 쓴다. 예시 데이터(is_sample)는 시야와 무관하다.

    `visitor`: 공개 체험 모드의 청중 공간(브라우저마다 하나). `None`은 발표자 · 평소 공간이고,
    마감 기록과 준법감시 지표는 이 공간만 센다.
    """

    def __init__(self, db_path: Path, view_bank: str | None = None):
        self.db_path = Path(db_path)
        self.view_bank = view_bank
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
                "view_bank": "TEXT",
                "visitor": "TEXT",   # 공개 체험 청중 공간. NULL은 발표자 · 평소
            }.items():
                if column not in existing:
                    c.execute(f"ALTER TABLE reviews ADD COLUMN {column} {definition}")
            _ensure_compliance(c)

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
            in_queue: bool | None = None, visitor: str | None = None) -> dict:
        now = datetime.now().isoformat(timespec="seconds")
        with self._conn() as c:
            cur = c.execute(
                "INSERT INTO reviews (tx_id, day, opinion, reason, related_tx_ids, visible_until,"
                " alert_received_at, created_at, rule_ids, in_queue, by_name, view_bank, visitor)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (r.tx_id, day, r.opinion, r.reason, json.dumps(related_tx_ids), visible_until,
                 alert_received_at, now, json.dumps(rule_ids or []), in_queue, r.by, self.view_bank, visitor))
            row = c.execute(f"SELECT {','.join(COLS)} FROM reviews WHERE id=?", (cur.lastrowid,)).fetchone()
        return self._out(row)

    def list(self, day: str | None = None, visitor: str | None = None) -> list[dict]:
        q = f"SELECT {','.join(COLS)} FROM reviews WHERE is_sample=0 AND view_bank IS ? AND visitor IS ?"
        args = (self.view_bank, visitor)
        if day:
            q, args = q + " AND day=?", (*args, day)
        with self._conn() as c:
            return [self._out(r) for r in c.execute(q + " ORDER BY id", args)]

    def history(self, tx_id: str, visitor: str | None = None) -> list[dict]:
        with self._conn() as c:
            return [self._out(r) for r in c.execute(
                f"SELECT {','.join(COLS)} FROM reviews WHERE tx_id=? AND is_sample=0 AND view_bank IS ?"
                " AND visitor IS ? ORDER BY id", (tx_id, self.view_bank, visitor))]

    def latest(self, day: str, visitor: str | None = None) -> dict[str, dict]:
        out: dict[str, dict] = {}
        for r in self.list(day, visitor):
            out[r["tx_id"]] = r  # id 순이라 마지막이 최신
        return out

    @staticmethod
    def _capture_day(c, day: str, alerts: list[tuple[str, list[str], bool]], sample: bool,
                     view_bank: str | None) -> None:
        for table in COMPLIANCE:
            c.execute(f"DELETE FROM {table} WHERE day=? AND is_sample=? AND view_bank IS ?", (day, sample, view_bank))
        c.execute("INSERT INTO compliance_days VALUES (?,?,?,?)", (day, sample, datetime.now().timestamp(), view_bank))
        c.executemany("INSERT INTO compliance_alerts VALUES (?,?,?,?,?,?)",
                      [(day, sample, tx_id, json.dumps(rule_ids), in_queue, view_bank)
                       for tx_id, rule_ids, in_queue in alerts])

    def capture_day(self, day: str, alerts: list[tuple[str, list[str], bool]]) -> None:
        """마감 때 목록 안과 목록 밖 규칙 경보를 같은 트랜잭션으로 기록한다."""
        with self._conn() as c:
            self._capture_day(c, day, alerts, False, self.view_bank)

    def replace_samples(self, days: dict[str, list[tuple[str, list[str], bool]]], reviews: list[tuple]) -> None:
        """예시 데이터만 교체한다. 검토 이력과 실제 마감 상태는 별도로 보존한다."""
        with self._conn() as c:
            c.execute("DELETE FROM reviews WHERE is_sample=1")
            c.execute("DELETE FROM compliance_days WHERE is_sample=1")
            c.execute("DELETE FROM compliance_alerts WHERE is_sample=1")
            for day, alerts in days.items():
                self._capture_day(c, day, alerts, True, None)
            c.executemany(
                "INSERT INTO reviews (tx_id, day, opinion, reason, related_tx_ids, visible_until,"
                " alert_received_at, created_at, rule_ids, in_queue, is_sample)"
                " VALUES (?,?,?,?,'[]',?,?,?,?,?,1)", reviews,
            )

    def compliance_snapshot(self) -> tuple[list, list, list]:
        cond, args = "is_sample=1 OR view_bank IS ?", (self.view_bank,)
        mine = f"WHERE {cond}"
        with self._conn() as c:
            c.row_factory = sqlite3.Row
            c.execute("BEGIN")
            days = c.execute(f"SELECT day, is_sample, closed_at FROM compliance_days {mine}", args).fetchall()
            alerts = c.execute(f"SELECT * FROM compliance_alerts {mine}", args).fetchall()
            reviews = c.execute(   # 청중 공간(visitor)의 의견은 준법감시 지표에 넣지 않는다
                "SELECT day, is_sample, tx_id, opinion, reason, rule_ids, in_queue, "
                f"alert_received_at, created_at FROM reviews WHERE ({cond}) AND visitor IS NULL ORDER BY id", args,
            ).fetchall()
        return days, alerts, reviews
