"""모의 의심거래 보고서 초안 — 저장 · 수정 · 버전 (공통 연동 명세 §4, SQLite).

- 고칠 때마다 새 버전 행을 더한다. 이전 버전은 지우거나 덮어쓰지 않는다(`(report_id, version)` 기본 키).
- 거래 사실 칸(일자 · 상대방 · 거래 내용 · 기준 · 점수)은 CaseFacts에서 가져오고 수정으로 바꾸지 않는다.
  사람이 고칠 수 있는 칸은 의심 근거 서술(`narrative`)과 분석 참고 메모(`notes`)뿐이다.
- 작성자 ≠ 검토자(업무규정 제82조 제2항). 검토자는 이 보고서의 어느 버전도 쓰지 않은 사람이어야 한다
  (바로 앞 버전만 보면 v2를 쓴 사람이 v3에서 검토자가 될 수 있다). 1판 작성자는 템플릿 생성기다.
- 같은 거래라도 시야(`view_bank`)가 다르면 사실 · 근거가 달라서, 시야마다 보고서를 따로 두고 같은 시야끼리만 읽고 고친다
  (전체 시야는 NULL). 시야 칸이 없던 때 저장한 행은 전체 시야로 본다.
- 실제 FIU 보고 양식이 아니다. 문구를 항상 넣는다.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, field_validator, model_validator

TEMPLATE_AUTHOR = "WhiteEye 템플릿 생성기"
DISCLAIMER = ("모의 의심거래 보고서 초안입니다. 실제 FIU 보고 양식이 아니며, 범죄를 확정하지 않습니다. "
              "AI 권고와 담당자 결정은 구분해 적었습니다.")
INSTITUTION = {"name": "모의 보고기관 (시연용)"}
CRITERION_NAMES = {1: "분산 송금", 2: "입금 후 송금", 3: "연쇄 이동", 4: "금액 급증", 5: "여러 계좌에서 모임"}
OPINION_NAMES = {"priority_report": "우선 보고 검토", "investigate": "추가 조사", "exclude": "제외"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS reports (
  report_id TEXT NOT NULL, version INTEGER NOT NULL, tx_id TEXT NOT NULL,
  body TEXT NOT NULL, created_at TEXT NOT NULL,
  PRIMARY KEY (report_id, version)
);
CREATE INDEX IF NOT EXISTS reports_tx ON reports(tx_id);
"""


class ReportCreate(BaseModel):
    tx_id: str


class ReportEdit(BaseModel):
    """사람이 고칠 수 있는 것: 담당자 서술(reviewer_narrative) · 메모(notes) · 상태 · 검토자.
    생성 서술(narrative)과 사실 · 기준 · 점수 칸은 고칠 수 없다(보내면 422). 내용을 고치면 이유(edit_reason)가 필요하다."""
    model_config = ConfigDict(extra="forbid")

    author: str
    reviewer: str | None = None
    reviewer_narrative: str | None = None
    notes: str | None = None
    edit_reason: str | None = None
    status: Literal["revised", "reviewed"] = "revised"
    base_version: int     # 읽은 버전. 그사이 새 버전이 생겼으면 409

    @model_validator(mode="after")
    def reason_for_content_change(self) -> "ReportEdit":
        if (self.reviewer_narrative is not None or self.notes is not None) and not (self.edit_reason or "").strip():
            raise ValueError("서술 · 메모를 고칠 때는 수정 이유(edit_reason)를 적어 주세요")
        return self

    @field_validator("author")
    @classmethod
    def author_not_blank(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("작성자를 적어 주세요")
        return v.strip()

    @field_validator("reviewer")
    @classmethod
    def reviewer_strip(cls, v: str | None) -> str | None:
        return v.strip() or None if v is not None else None

    @model_validator(mode="after")
    def separate_roles(self):
        if self.reviewer is not None and self.reviewer == self.author:
            raise ValueError("작성자와 검토자는 달라야 합니다(업무규정 제82조 제2항)")
        if self.status == "reviewed" and self.reviewer is None:
            raise ValueError("검토 완료에는 검토자가 필요합니다")
        return self


class Conflict(Exception):
    """이미 있는 보고서이거나, 수정 기준 버전이 최신이 아님."""


class RoleClash(Exception):
    """검토자가 이 보고서의 어느 버전을 쓴 사람과 같음(업무규정 제82조 제2항)."""


def _reviewer_line(review: dict) -> str:
    return f"담당자 의견: {OPINION_NAMES[review['opinion']]} — {review['reason']}"


def _narrative(facts: dict, review: dict) -> str:
    t = facts["target"]
    met = [CRITERION_NAMES.get(c["id"], f"기준 {c['id']}") for c in facts["criteria"] if c["met"]]
    basis = ", ".join(met) if met else "해당 심사 기준 없음"
    return (f"{facts['tx_time']}에 {t['sender']} 계좌에서 {t['receiver']} 계좌로 "
            f"{t['amount_paid']:,.2f} {t['payment_currency']}(약 {t['amount_usd']:,.2f} USD)를 "
            f"{t['payment_format']} 방식으로 보냈습니다. 해당 심사 기준: {basis}. "
            f"모델 위험 점수 {facts['score']:.4f}, 당일 순위 {facts['rank_in_day']}위. "
            f"담당자 의견: {OPINION_NAMES[review['opinion']]} — {review['reason']}")


def _assist_narrative(ai: dict) -> str:
    """검증을 통과해 화면에 내보낸 문장만 잇는다(검증 실패 문장은 이미 빠져 있음)."""
    parts = [s["text"] for k in ("facts", "criteria", "inferences") for s in ai.get(k, [])]
    return " ".join(parts)


def report_id_for(case_id: str, view_bank: str | None, visitor: str | None = None) -> str:
    """전체 시야는 `R-<case_id>`, 은행 시야는 `R-view-070-<case_id>`. case_id는 `C-`로 시작해 서로 겹치지 않는다.

    공개 체험 청중 공간은 끝에 `-u<방문자 해시 10자>`를 붙인다 — 청중끼리, 발표자와 ID가 겹치지 않게.
    방문자 ID 자체는 넣지 않는다(보고서를 남에게 보여 줘도 ID가 드러나지 않게).
    """
    base = f"R-{case_id}" if view_bank is None else f"R-view-{view_bank}-{case_id}"
    return base if visitor is None else f"{base}-u{hashlib.sha256(visitor.encode()).hexdigest()[:10]}"


def draft_from(facts: dict, review: dict, now: str, assist: dict | None = None, visitor: str | None = None) -> dict:
    """CaseFacts와 담당자 최신 의견으로 1판을 만든다. 검증을 거친 심사 의견(assist)이 있으면 그 문장 · 인용 ·
    검증 결과를 쓰고, 없으면 템플릿 문장만 쓴다. AI 권고는 담당자 의견과 다른 칸에 둔다."""
    t = facts["target"]
    ai = (assist or {}).get("ai_assist")
    return {
        "report_id": report_id_for(facts["case_id"], facts["view_bank"], visitor),
        "case_id": facts["case_id"],
        "tx_id": t["tx_id"],
        "version": 1,
        "previous_version": None,
        "status": "draft",
        "created_at": now,
        "as_of": facts["as_of"],
        "author": TEMPLATE_AUTHOR,
        "reviewer": None,
        "sections": {
            "1_institution": INSTITUTION,
            "2_date_place": {"tx_time": facts["tx_time"], "day": facts["tx_time"][:10],
                             "channel": t["payment_format"]},
            "3_counterparty": {"sender": t["sender"], "receiver": t["receiver"]},
            "4_transaction": {k: t[k] for k in ("amount_paid", "payment_currency", "amount_received",
                                                "receiving_currency", "amount_usd", "payment_format")},
            "5_suspicion_basis": {
                "criteria": [{"id": c["id"], "name": CRITERION_NAMES.get(c["id"]), "values": c["values"],
                              "evidence_tx_ids": c["evidence_tx_ids"]}
                             for c in facts["criteria"] if c["met"]],
                "model_score": facts["score"],
                "rank_in_day": facts["rank_in_day"],
                "model_run_id": facts["model_run_id"],
                "reviewer_opinion": {k: review.get(k) for k in ("opinion", "reason", "created_at", "by")},
                "ai_recommendation": ai["ai_recommendation"] if ai else None,
                # 생성 방식 · 시각: 템플릿 · 저장본 · 실제 RAG 문장을 구분한다
                "ai_generator": {"mode": assist.get("mode"), "generated_at": assist.get("generated_at"),
                                 "kb_version": assist.get("kb_version")} if ai else None,
                "narrative": (_assist_narrative(ai) + " " + _reviewer_line(review)) if ai else _narrative(facts, review),  # 생성 서술(읽기 전용)
                "reviewer_narrative": "",                  # 담당자가 덧붙이는 서술
            },
            "6_analysis_notes": {
                "related": [{"tx_id": r["tx"]["tx_id"], "hop": r["hop"], "relation": r["relation"],
                             "after_target": r["after_target"]} for r in facts["related"]],
                "unknowns": facts["unknowns"],
                "notes": "",
            },
        },
        "citations": list(ai.get("citations", [])) if ai else [],
        "validation": assist["validation"] if ai else {"ok": True, "issues": []},
        "validation_state": "validated",   # 사람이 서술을 고치면 needs_revalidation
        "edit_reason": None,
        "disclaimer": DISCLAIMER,
    }


class ReportStore:
    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._conn() as c:
            c.executescript(SCHEMA)
            existing = {row[1] for row in c.execute("PRAGMA table_info(reports)")}
            if "view_bank" not in existing:
                c.execute("ALTER TABLE reports ADD COLUMN view_bank TEXT")
            if "visitor" not in existing:   # 공개 체험 청중 공간. NULL은 발표자 · 평소
                c.execute("ALTER TABLE reports ADD COLUMN visitor TEXT")

    def _conn(self) -> sqlite3.Connection:
        return sqlite3.connect(self.db_path, isolation_level=None)

    def latest_for_tx(self, tx_id: str, view_bank: str | None, visitor: str | None = None) -> dict | None:
        with self._conn() as c:
            row = c.execute("SELECT body FROM reports WHERE tx_id=? AND view_bank IS ? AND visitor IS ?"
                            " ORDER BY version DESC LIMIT 1", (tx_id, view_bank, visitor)).fetchone()
        return json.loads(row[0]) if row else None

    def create(self, body: dict, view_bank: str | None, visitor: str | None = None) -> dict:
        with self._conn() as c:
            c.execute("BEGIN IMMEDIATE")
            try:
                old = c.execute("SELECT report_id FROM reports WHERE tx_id=? AND view_bank IS ? AND visitor IS ? LIMIT 1",
                                (body["tx_id"], view_bank, visitor)).fetchone()
                if old:
                    raise Conflict(f"이 거래의 보고서가 이미 있습니다: {old[0]} — 수정은 PUT으로")
                self._insert(c, body, view_bank, visitor)
                c.execute("COMMIT")
            except BaseException:
                c.execute("ROLLBACK")
                raise
        return body

    @staticmethod
    def _insert(c: sqlite3.Connection, body: dict, view_bank: str | None, visitor: str | None) -> None:
        c.execute("INSERT INTO reports (report_id, version, tx_id, body, created_at, view_bank, visitor)"
                  " VALUES (?,?,?,?,?,?,?)",
                  (body["report_id"], body["version"], body["tx_id"],
                   json.dumps(body, ensure_ascii=False), body["created_at"], view_bank, visitor))

    def versions(self, report_id: str, view_bank: str | None, visitor: str | None = None) -> list[dict]:
        with self._conn() as c:
            return [json.loads(r[0]) for r in c.execute(
                "SELECT body FROM reports WHERE report_id=? AND view_bank IS ? AND visitor IS ? ORDER BY version",
                (report_id, view_bank, visitor))]

    def edit(self, report_id: str, e: ReportEdit, view_bank: str | None, visitor: str | None = None) -> dict | None:
        """새 버전을 더한다. 이 시야에 보고서가 없으면 None. 기준 버전이 최신이 아니면 Conflict."""
        with self._conn() as c:
            c.execute("BEGIN IMMEDIATE")
            try:
                row = c.execute("SELECT body FROM reports WHERE report_id=? AND view_bank IS ? AND visitor IS ?"
                                " ORDER BY version DESC LIMIT 1", (report_id, view_bank, visitor)).fetchone()
                if row is None:
                    c.execute("ROLLBACK")
                    return None
                prev = json.loads(row[0])
                bodies = [json.loads(b) for (b,) in c.execute(
                    "SELECT body FROM reports WHERE report_id=? AND view_bank IS ? AND visitor IS ?",
                    (report_id, view_bank, visitor))]
                authors = {b["author"] for b in bodies} | {e.author}
                # 보고서의 근거가 된 담당자 의견을 쓴 사람도 작성자로 본다(FE #14와 같은 규칙)
                authors |= {by for b in bodies if (by := b["sections"]["5_suspicion_basis"]["reviewer_opinion"].get("by"))}
                if e.reviewer is not None and e.reviewer in authors:
                    raise RoleClash("검토자는 이 보고서의 어느 버전도, 근거가 된 담당자 의견도 쓰지 않은 사람이어야 합니다"
                                    "(업무규정 제82조 제2항)")
                if e.base_version != prev["version"]:
                    raise Conflict(f"최신 버전은 {prev['version']}입니다. 다시 읽고 고쳐 주세요")
                body = json.loads(row[0])
                body.update(version=prev["version"] + 1, previous_version=prev["version"], status=e.status,
                            author=e.author, reviewer=e.reviewer, edit_reason=e.edit_reason,
                            created_at=datetime.now().isoformat(timespec="seconds"))
                if e.reviewer_narrative is not None:
                    body["sections"]["5_suspicion_basis"]["reviewer_narrative"] = e.reviewer_narrative
                    body["validation_state"] = "needs_revalidation"
                if e.notes is not None:
                    body["sections"]["6_analysis_notes"]["notes"] = e.notes
                self._insert(c, body, view_bank, visitor)
                c.execute("COMMIT")
            except BaseException:
                if c.in_transaction:
                    c.execute("ROLLBACK")
                raise
        return body
