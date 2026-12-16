"""심사 · 보고 지원의 입력(CaseFacts)과 AI 출력(심사 의견) 구조 — 팀 합의 전 초안.

원칙
- 거래 사실(금액 · 시각 · 계좌 · 횟수 · 합계)은 SQL · Python 으로 계산해 CaseFacts 에 담는다. LLM 은 계산하지 않는다.
- LLM 출력의 숫자 · 거래 ID 는 반드시 CaseFacts 의 특정 값(ref)에 연결한다. 연결 규칙은 validate.py.
- 정답 라벨 · split · 패턴/그룹 ID 는 CaseFacts 에 넣지 않는다(BE contracts.FORBIDDEN_COLUMNS 와 같은 규칙).

ref 문법 (값 하나를 가리키는 문자열)
  tx:<tx_id>.<field>        거래 사실 (field 는 TxFact 의 필드 이름)
  agg:<name>                미리 계산한 집계값 (예: agg:sender_out_24h_total)
  crit:<id>.<key>           심사 기준 계산값 (예: crit:1.n_receivers)
"""
from __future__ import annotations

from dataclasses import dataclass, field, fields
from typing import Any

# BE whiteeye_be/contracts.py TXN_COLUMNS 와 같은 이름
TX_FIELDS = ("tx_id", "timestamp", "sender", "receiver", "amount_paid", "payment_currency",
             "amount_received", "receiving_currency", "payment_format", "amount_usd")
TX_AMOUNT_FIELDS = ("amount_paid", "amount_received", "amount_usd")
FORBIDDEN_KEYS = {"true_label", "is_laundering", "split", "pattern_id", "group_id", "pattern_type"}

# 심사 기준 정의 — 수치는 팀이 정한 조건이며 법령 · 감독 기준이 아니다.
# ①~④ 는 BE whiteeye_be/criteria.py (12/9) 구현값, ⑤ 는 D-D2 확정(12/10, spec INTERFACE §6).
# D-D3 확정: ④ 이전 송금 3건 미만이면 met=null(판단 불가) → min_prior_sends. ④ 비교 통화(USD · 보낸 통화)는
# 팀 논의 중이라 검증기는 BE 가 준 met · values 를 그대로 쓰고 통화 규칙을 두지 않는다.
CRITERIA: dict[int, dict[str, Any]] = {
    1: {"name": "분산 송금", "status": "BE 구현", "thresholds": {"window_hours": 24, "min_receivers": 3}},
    2: {"name": "입금 후 송금", "status": "BE 구현", "thresholds": {"window_hours": 24, "min_ratio": 0.5}},
    3: {"name": "연쇄 이동", "status": "BE 구현", "thresholds": {"window_hours": 24, "min_depth": 3}},
    4: {"name": "금액 급증", "status": "BE 구현", "thresholds": {"multiple": 5, "min_prior_sends": 3}},
    5: {"name": "여러 계좌에서 모임", "status": "확정(D-D2)", "thresholds": {"window_hours": 24, "min_senders": 3}},
}

OPINION_LABELS = ("추가 검토 권고", "우선 검토 권고", "판단 보류", "특이사항 없음")   # 옛 형식 `opinion`
# spec INTERFACE §3 `ai_recommendation`: AI 권고일 뿐 담당자 결정이 아니다. AI 는 제외를 권고하지 않는다.
AI_RECOMMENDATIONS = ("recommend_priority_review", "recommend_investigation")
# 담당자 결정 값(BE POST /api/reviews `opinion`) — AI 출력에 나오면 역할 혼동
REVIEWER_DECISIONS = ("priority_report", "investigate", "exclude", "우선 보고 검토", "우선 보고", "추가 조사", "제외",
                      "보고 대상", "보고 결정", "보고 완료")


@dataclass(frozen=True)
class TxFact:
    tx_id: str
    timestamp: str            # "YYYY-MM-DD HH:MM"
    sender: str
    receiver: str
    amount_paid: float
    payment_currency: str
    amount_received: float
    receiving_currency: str
    payment_format: str
    amount_usd: float | None = None   # spec CaseFacts target 의 USD 환산값(있으면)

    @property
    def ts(self) -> str:
        """비교용 시각 "YYYY-MM-DD HH:MM" (spec 의 "T" 구분자 · 초 제거)."""
        return norm_ts(self.timestamp)


def norm_ts(t: str | None) -> str:
    return (t or "").replace("T", " ")[:16]


@dataclass(frozen=True)
class CriterionResult:
    id: int
    met: bool | None          # None = 판단 불가(예: 이력 부족, spec CaseFacts `met: null`)
    values: dict[str, float] = field(default_factory=dict)       # 예: {"n_receivers": 4}
    evidence_tx_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class RelatedTx:
    tx: TxFact
    relation: str             # "direct" | "2-hop" 또는 spec 의 설명 문장
    after_target: bool | None = None   # None 이면 대상 거래 시각과 비교해 정한다
    hop: int | None = None
    direction: str | None = None
    method: str | None = None


@dataclass
class CaseFacts:
    case_id: str
    target: TxFact
    day: str
    score: float | None = None
    rank_in_day: int | None = None
    criteria: list[CriterionResult] = field(default_factory=list)
    related: list[RelatedTx] = field(default_factory=list)
    aggregates: dict[str, float] = field(default_factory=dict)
    as_of: str | None = None          # spec visible_until. 없으면 대상 거래 시각을 기준으로 본다(cutoff)
    unknowns: list[str] = field(default_factory=list)
    model_run_id: str | None = None
    criteria_version: str | None = None
    view_bank: str | None = None      # 은행 시야(공통 명세 §7-1). 「070 은행」의 070은 사례 값으로 본다. None은 전체 시야

    def __post_init__(self):
        bad = FORBIDDEN_KEYS & set(self.aggregates)
        if bad:
            raise ValueError(f"CaseFacts 에 넣으면 안 되는 값: {sorted(bad)}")
        ids = [self.target.tx_id] + [r.tx.tx_id for r in self.related]
        if len(ids) != len(set(ids)):
            raise ValueError("tx_id 중복")
        for c in self.criteria:
            if c.id not in CRITERIA:
                raise ValueError(f"알 수 없는 심사 기준 {c.id}")

    # ------------------------------------------------------------------ spec JSON
    @classmethod
    def from_dict(cls, d: dict) -> "CaseFacts":
        """spec INTERFACE §2 CaseFacts JSON → CaseFacts. 모르는 키는 무시(정답 라벨 키는 거부)."""
        bad = FORBIDDEN_KEYS & (set(d) | set(d.get("target", {})))
        if bad:
            raise ValueError(f"CaseFacts 에 넣으면 안 되는 값: {sorted(bad)}")

        def tx(x: dict) -> TxFact:
            return TxFact(**{k: x.get(k) for k in TX_FIELDS if k in x or k != "amount_usd"})

        return cls(
            case_id=d["case_id"], target=tx(d["target"]),
            day=d.get("day") or norm_ts(d.get("tx_time") or d["target"]["timestamp"])[:10],
            score=d.get("score"), rank_in_day=d.get("rank_in_day"),
            criteria=[CriterionResult(int(c["id"]), c.get("met"), dict(c.get("values", {})),
                                      tuple(c.get("evidence_tx_ids", ()))) for c in d.get("criteria", [])],
            related=[RelatedTx(tx(r["tx"]), r.get("relation", ""), r.get("after_target"), r.get("hop"),
                               r.get("direction"), r.get("method")) for r in d.get("related", [])],
            aggregates=dict(d.get("aggregates", {})), as_of=d.get("as_of"), unknowns=list(d.get("unknowns", [])),
            model_run_id=d.get("model_run_id"), criteria_version=d.get("criteria_version"),
            view_bank=None if d.get("view_bank") is None else str(d["view_bank"]))

    # ------------------------------------------------------------------ 시각
    @property
    def tx_time(self) -> str:
        return self.target.ts

    @property
    def cutoff(self) -> str:
        """이 시각 이후 거래 · 사건은 의견에 쓸 수 없다: as_of(visible_until). 없으면 대상 거래 시각."""
        return norm_ts(self.as_of) if self.as_of else self.target.ts

    def is_after_target(self, tx_id: str) -> bool:
        r = next((r for r in self.related if r.tx.tx_id == tx_id), None)
        if r is None:
            return False
        return r.after_target if r.after_target is not None else r.tx.ts > self.target.ts

    # ------------------------------------------------------------------ 조회
    def txs(self) -> dict[str, TxFact]:
        return {self.target.tx_id: self.target, **{r.tx.tx_id: r.tx for r in self.related}}

    def criterion(self, cid: int) -> CriterionResult | None:
        return next((c for c in self.criteria if c.id == cid), None)

    def resolve(self, ref: str) -> Any:
        """ref → 값. 없으면 KeyError."""
        kind, _, rest = ref.partition(":")
        if kind == "tx":
            tx_id, _, f = rest.rpartition(".")
            tx = self.txs()[tx_id]
            if f not in TX_FIELDS:
                raise KeyError(ref)
            return getattr(tx, f)
        if kind == "agg":
            return self.aggregates[rest]
        if kind == "crit":
            cid, _, key = rest.partition(".")
            c = self.criterion(int(cid))
            if c is None:
                raise KeyError(ref)
            return c.values[key]
        raise KeyError(ref)

    def all_values(self) -> dict[str, Any]:
        """모든 ref → 값 (숫자 오연결 탐지용)."""
        out: dict[str, Any] = {}
        for tx in self.txs().values():
            for f in fields(tx):
                out[f"tx:{tx.tx_id}.{f.name}"] = getattr(tx, f.name)
        for k, v in self.aggregates.items():
            out[f"agg:{k}"] = v
        for c in self.criteria:
            for k, v in c.values.items():
                out[f"crit:{c.id}.{k}"] = v
        return out
