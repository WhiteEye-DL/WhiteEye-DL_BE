"""RAG 심사 의견 생성 · 검증 (공통 연동 명세 §3 · §3-1 · §5).

생성기는 `generate(case_facts, retrieved) -> review_opinion` 한 가지 모양이다. 유료 LLM API는 부르지 않는다(D-F2).
- template: CaseFacts 값으로 만든 템플릿 문장(값 주소 refs를 붙임). 항상 쓸 수 있고, 검증 실패 때 대체 문장으로도 쓴다.
- stored: 하위 에이전트 등이 미리 만든 심사 의견 JSON을 `<폴더>/<case_id>.json`(은행 시야는 `<폴더>/view-070/`)에서 읽는다(이재혁 생성 시험 결과).

검증은 AI 저장소 `main`의 검증기(`vendor/review_validator`, 출처 커밋은 그 폴더 SOURCE.md)로 한다.
법령 조각 파일(`laws.jsonl`, 저장소 밖)을 주면 국내 법령 인용(`FTRA_Act-제4조-1` 같은 조각 ID)을 원문과 대조한다.
주지 않으면 조각 ID를 모르는 문서로 보고 막는다 — 그래서 stored 방식은 서버 시작 때 이 파일을 요구한다.
검증 실패(`severity=error`) 문장은 화면 · 보고서에 내보내지 않고, 사실 문장이 전부 실패하면 템플릿 사실 문장으로 바꾼다.
"""
from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol

from .vendor.review_validator import CaseFacts as VCaseFacts
from .vendor.review_validator import LawChunk, annotate_opinion, kb_version, load_laws, validate_opinion

PROMPT_VERSION = "template-v1"
CHECKS = ["거래 목적과 고객 정보(직업 · 계좌 개설일)를 확인하세요.",
          "관련 거래의 상대 계좌가 다른 경보에도 나오는지 확인하세요."]


def _tx(t: str) -> str:
    return f"TX{t}"


def _template_facts(f: dict) -> list[dict]:
    t, tid = f["target"], f["target"]["tx_id"]
    a = f["aggregates"]
    # 은행 시야면 건수가 그 은행에서 보이는 거래만 센 값이다(다른 은행 계좌의 타행 거래는 빠짐). 은행 번호는 숫자라 쓰지 않는다.
    scope = "이 은행에서 보이는 거래로 " if f.get("view_bank") is not None else ""
    out = [{
        "text": (f"거래 {_tx(tid)}는 {t['timestamp'][:16].replace('T', ' ')}에 {t['sender']} 계좌에서 "
                 f"{t['receiver']} 계좌로 {t['amount_paid']:,.2f} {t['payment_currency']}를 "
                 f"{t['payment_format']} 방식으로 보낸 거래입니다."),
        "refs": [f"tx:{tid}.{k}" for k in ("timestamp", "sender", "receiver", "amount_paid", "payment_currency",
                                           "payment_format")],
    }, {
        "text": f"USD로 환산하면 약 {t['amount_usd']:,.2f} USD입니다.",
        "refs": [f"tx:{tid}.amount_usd"],
    }, {
        "text": (f"보내는 계좌는 {scope}직전 하루 동안 {a['sender_out_24h_count']}건을 보내고 "
                 f"{a['sender_in_24h_count']}건을 받았습니다."),
        "refs": ["agg:sender_out_24h_count", "agg:sender_in_24h_count"],
    }, {
        "text": f"받는 계좌는 {scope}직전 하루 동안 {a['receiver_in_24h_count']}건을 받았습니다.",
        "refs": ["agg:receiver_in_24h_count"],
    }]
    return out


def _criterion_text(c: dict) -> tuple[str, list[str]] | None:
    v, cid = c["values"], c["id"]
    if cid == 1:
        return (f"① 분산 송금: 24시간 안에 서로 다른 {v['n_receivers']}곳으로 보냈습니다.", ["crit:1.n_receivers"])
    if cid == 2:
        return (f"② 입금 후 송금: 24시간 안에 받은 금액이 USD 환산으로 이번 송금액의 {v['recv_ratio'] * 100:.1f}%입니다.",
                ["crit:2.recv_ratio"])
    if cid == 3:
        return (f"③ 연쇄 이동: 시각이 앞서는 입금을 거꾸로 따라가면 {v['chain_depth']}단계로 이어져 보내는 계좌로 들어옵니다.",
                ["crit:3.chain_depth"])
    if cid == 4:
        if v["usd_to_median_ratio"] is None:
            return ("이전 송금의 USD 중앙값은 0달러입니다.", ["crit:4.prior_median_usd"])
        return (f"④ 금액 급증: 이번 송금액이 이전 송금 {v['n_prior_sends']}건 중앙값의 "
                f"{v['usd_to_median_ratio']:.1f}배입니다.",
                ["crit:4.n_prior_sends", "crit:4.usd_to_median_ratio"])
    if cid == 5:
        return (f"⑤ 여러 계좌에서 모임: 24시간 안에 서로 다른 {v['n_senders_to_receiver']}곳에서 받는 계좌로 보냈습니다.",
                ["crit:5.n_senders_to_receiver"])
    return None


def _without_view_bank(text: str, f: dict) -> str:
    """문장에서 이 시야 은행 번호(「070 은행」 · 「070은행」 · 「070번 은행」)를 지운 것"""
    bank = f.get("view_bank")
    if not bank:
        return text
    return re.sub(rf"(?<![\d:]){re.escape(str(bank))}\s*(?:번\s*)?은행", "은행", text)


def template_opinion(f: dict) -> dict:
    crit = []
    for c in f["criteria"]:
        if c["met"]:
            got = _criterion_text(c)
            if got:
                crit.append({"id": c["id"], "text": got[0], "refs": got[1]})
    basis = [r for x in crit for r in x["refs"]]
    inferences = ([{"text": "해당하는 심사 기준이 있어 담당자가 관련 거래를 함께 확인할 필요가 있습니다.",
                    "basis_refs": basis}] if basis else [])
    return {
        "case_id": f["case_id"],
        "facts": _template_facts(f),
        "inferences": inferences,
        "criteria": crit,
        "citations": [],
        # 날짜 · 건수가 든 unknowns는 검증기가 값 주소로 확인할 수 없어 뺀다(CaseFacts · 보고서 6번 칸에는 그대로 있음).
        # 은행 시야 번호(「070 은행」)는 검증기가 view_bank로 확인하므로, 기준 번호 ①~⑤는 숫자가 아니므로 치지 않는다(AI #13)
        "missing_info": [u for u in f["unknowns"] if not any(ch.isdecimal() for ch in _without_view_bank(u, f))],
        "additional_checks": list(CHECKS),
        "ai_recommendation": "recommend_investigation",
        "generator": {"mode": "template", "model": None, "runtime": "WhiteEye BE",
                      "prompt_version": PROMPT_VERSION, "kb_version": None},
    }


class Generator(Protocol):
    mode: str

    def generate(self, case_facts: dict, retrieved: list[dict]) -> dict | None: ...


class TemplateGenerator:
    mode = "template"

    def generate(self, case_facts: dict, retrieved: list[dict]) -> dict:
        return template_opinion(case_facts)


class StoredGenerator:
    """저장본을 읽는다. 없으면 None(생성 불가).

    - 전체 시야 CaseFacts(`view_bank: null`): `<root>/<case_id>.json`
    - 은행 시야 CaseFacts(`view_bank: "070"`): `<root>/view-070/<case_id>.json`
    같은 case_id라도 시야가 다르면 사실 · 근거가 달라서, 전체 시야로 만든 의견이 은행 화면 · 보고서에 나오지 않게 폴더를 나눈다.
    """
    mode = "stored"

    def __init__(self, root: Path):
        self.root = Path(root)

    def path_for(self, case_facts: dict) -> Path:
        view = case_facts.get("view_bank")
        folder = self.root if view is None else self.root / f"view-{view}"
        return folder / f"{case_facts['case_id']}.json"

    def generate(self, case_facts: dict, retrieved: list[dict]) -> dict | None:
        p = self.path_for(case_facts)
        if not p.exists():
            return None
        return json.loads(p.read_text(encoding="utf-8"))


@dataclass(frozen=True)
class LawKB:
    """법령 조각(laws.jsonl)과 그 버전(`laws-<SHA-256 앞 12자리>`, 생성 쪽 `generator.kb_version`과 같은 값)."""
    chunks: dict[str, LawChunk]
    version: str


def load_law_kb(path: Path) -> LawKB:
    path = Path(path)
    if not path.is_file():
        raise RuntimeError(f"법령 조각 파일(laws.jsonl)이 없습니다: {path} — WHITEEYE_LAWS_PATH를 확인하세요")
    return LawKB(load_laws(path), kb_version(path))


def _validation(res) -> dict[str, Any]:
    return {"ok": res.ok, "issues": [{"code": i.code, "where": i.where, "message": i.message,
                                      "severity": i.severity} for i in res.issues]}


def assist(case_facts: dict, generator: Generator, retrieved: list[dict] | None = None,
           laws: LawKB | None = None) -> dict:
    """생성 → 검증 → 표시 상태. 반환: {status, ai_assist, validation, sentences, generated_at, as_of, kb_version}.
    kb_version은 검증에 쓴 법령 조각 버전(laws 없이 검증했으면 None).

    status: ready(error 없음) · blocked(error 문장 있음 — 그 문장은 ai_assist에서 빼고 sentences에 이유를 남김) ·
    failed(생성 결과 없음 · 형식 오류)."""
    now = datetime.now().isoformat(timespec="seconds")
    base = {"generated_at": now, "as_of": case_facts["as_of"], "mode": generator.mode,
            "kb_version": laws.version if laws else None}
    op = generator.generate(case_facts, retrieved or [])
    if op is None:
        return {**base, "status": "failed", "ai_assist": None, "validation": None, "sentences": [],
                "reason": "생성 결과 없음"}
    facts = VCaseFacts.from_dict(case_facts)
    res = validate_opinion(op, facts, laws=laws.chunks if laws else None)
    sentences = annotate_opinion(op, res)
    if any(i.where in ("case_id", "ai_recommendation", "opinion") or i.code.startswith("SCHEMA")
           for i in res.issues if i.severity == "error"):
        return {**base, "status": "failed", "ai_assist": None, "validation": _validation(res),
                "sentences": sentences, "reason": "형식 · 권고 오류"}
    blocked = {s["where"] for s in sentences if s["status"] == "blocked"}
    shown = {k: v for k, v in op.items()}
    for key in ("facts", "inferences", "criteria", "additional_checks", "missing_info", "citations"):
        shown[key] = [s for i, s in enumerate(op.get(key, []) or []) if f"{key}[{i}]" not in blocked]
    replaced = False
    if op.get("facts") and not shown["facts"]:
        shown["facts"] = _template_facts(case_facts)   # 사실 문장이 전부 실패 → CaseFacts 템플릿 문장
        replaced = True
    return {**base, "status": "blocked" if blocked else "ready", "ai_assist": shown,
            "validation": _validation(res), "sentences": sentences, "facts_replaced_by_template": replaced}


def public_assist(result: dict) -> dict:
    """내부 검증 결과에서 화면과 보고서에 내보낼 필드만 고른다."""
    failed = result["status"] == "failed"
    hidden = {s["where"] for s in result["sentences"] if failed or s["status"] == "blocked"}
    if not failed and not hidden:
        return result
    sentences = [
        {"where": s["where"], "codes": s["codes"]} if s["where"] in hidden else s
        for s in result["sentences"]
    ]
    validation = result["validation"]
    if validation is not None:
        # 진단 문구에도 검증에서 걸린 금액이나 인용 조각이 섞일 수 있다.
        issues = [
            {**issue, "message": "검증을 통과하지 못한 결과의 세부 내용은 숨겼습니다."}
            if failed or issue["where"] in hidden else issue
            for issue in validation["issues"]
        ]
        validation = {**validation, "issues": issues}
    return {**result, "sentences": sentences, "validation": validation}


def make_generator(mode: str, store: Path) -> Generator:
    if mode == "template":
        return TemplateGenerator()
    if mode == "stored":
        return StoredGenerator(store)
    raise ValueError(f"알 수 없는 생성 방식 {mode!r} (template · stored)")


def law_kb_for(mode: str, laws_path: Path | None) -> LawKB | None:
    """서버 시작 때 부른다. stored(RAG 결과)는 법령을 조각 ID로 인용하므로 laws 없이 돌리면 인용이 전부 숨겨진다 —
    조용히 숨기지 않고 시작을 멈춘다. template은 인용이 없어 laws가 없어도 된다."""
    if laws_path is None:
        if mode == "stored":
            raise RuntimeError("stored 생성 방식은 법령 조각 파일이 필요합니다 — WHITEEYE_LAWS_PATH에 laws.jsonl 경로를 설정하세요")
        return None
    return load_law_kb(laws_path)


class AssistStore:
    """생성 · 검증 결과를 쌓아 둔다(덮어쓰지 않음). 화면은 지금 시야(`view_bank`)의 가장 최근 것을 읽는다.

    같은 거래라도 시야가 다르면 사실 · 근거가 달라서, 시야를 같이 저장하고 같은 시야끼리만 읽는다
    (전체 시야는 NULL). 시야 칸이 없던 때 저장한 행은 전체 시야로 본다.
    공개 체험 모드에서는 방문자(`visitor`)별로도 나눈다 — NULL은 발표자 · 평소 공간."""

    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.db_path) as c:
            c.execute("CREATE TABLE IF NOT EXISTS review_assist (id INTEGER PRIMARY KEY AUTOINCREMENT,"
                      " tx_id TEXT NOT NULL, body TEXT NOT NULL, created_at TEXT NOT NULL)")
            c.execute("CREATE INDEX IF NOT EXISTS review_assist_tx ON review_assist(tx_id)")
            if "view_bank" not in {row[1] for row in c.execute("PRAGMA table_info(review_assist)")}:
                c.execute("ALTER TABLE review_assist ADD COLUMN view_bank TEXT")
            if "visitor" not in {row[1] for row in c.execute("PRAGMA table_info(review_assist)")}:
                c.execute("ALTER TABLE review_assist ADD COLUMN visitor TEXT")

    def add(self, tx_id: str, body: dict, view_bank: str | None, visitor: str | None = None) -> dict:
        with sqlite3.connect(self.db_path) as c:
            c.execute("INSERT INTO review_assist (tx_id, body, created_at, view_bank, visitor) VALUES (?,?,?,?,?)",
                      (tx_id, json.dumps(body, ensure_ascii=False), body["generated_at"], view_bank, visitor))
        return body

    def latest(self, tx_id: str, view_bank: str | None, visitor: str | None = None) -> dict | None:
        with sqlite3.connect(self.db_path) as c:
            row = c.execute("SELECT body FROM review_assist WHERE tx_id=? AND view_bank IS ? AND visitor IS ?"
                            " ORDER BY id DESC LIMIT 1", (tx_id, view_bank, visitor)).fetchone()
        return json.loads(row[0]) if row else None
