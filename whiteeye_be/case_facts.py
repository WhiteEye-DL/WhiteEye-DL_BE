"""CaseFacts — 심사 대상 거래의 사실 · 집계 · 심사 기준을 프로그램으로 계산한다 (공통 연동 명세 §2).

RAG는 이 값과 검색한 법령만 보고 문장을 쓴다. LLM은 계산하지 않는다.

- 심사 기준은 서빙 파일과 같은 ①~⑤ 구현(`CriteriaIndex`)을 그대로 쓴다. 경계 조건(같은 분 제외 · ② USD 환산 ·
  ④ 이력 3건 미만 판단 불가)은 2026-12-10 합의대로 넣었고, `CRITERIA_VERSION`으로 구분한다.
- `as_of`(= visible_until) 이후 거래는 어디에도 넣지 않는다. 관련 거래 중 기준 거래 뒤 · as_of 이전
  거래는 `after_target: true`로 표시하고, 심사 기준 근거로 쓰지 않는다.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from .config import Settings
from .contracts import SERVE_TXN_COLUMNS
from .criteria import MIN_PRIOR_SENDS, WINDOW, CriteriaIndex
from .related import NotVisible, RelatedIndex, relation_label

CRITERIA_VERSION = "be-v3-c1to5"
# 한 기준에 붙이는 근거 거래 수 상한. 허브 계좌는 하루 1만 건 넘게 보내서(070 ① 최대 18,588건) CaseFacts가 수백 KB가 된다.
# 넘치면 이번 거래에 가까운(나중) 것만 남기고 unknowns에 원래 건수를 적는다. 판정 값(values)은 전체로 계산한 그대로다.
EVIDENCE_LIMIT = 50

_ISO = "%Y-%m-%dT%H:%M:%S"
_ALWAYS_UNKNOWN = [
    "고객 정보 · 거래 목적 · 계좌 개설일은 데이터에 없음",
    "같은 분에 일어난 거래는 앞뒤를 알 수 없어 심사 기준 · 집계에서 뺐음",
]


_VIEW_UNKNOWN = "상대 계좌의 다른 은행 거래는 이 은행에서 확인할 수 없음 — 관련 거래 · 집계 · 심사 기준은 이 은행이 관여한 거래만 셈"


def _iso(ts) -> str:
    return pd.Timestamp(ts).strftime(_ISO)


def _num(v):
    if v is None:
        return None
    v = float(v)
    return None if np.isnan(v) else v


class CaseFactsIndex:
    """서빙 파일을 한 번 색인해 거래별 CaseFacts를 만든다. 앱 시작 때 한 번 만든다."""

    def __init__(self, txns: pd.DataFrame, scores: pd.DataFrame, settings: Settings,
                 criteria: CriteriaIndex | None = None, related: RelatedIndex | None = None,
                 view_bank: str | None = None):
        self.settings = settings
        self.view_bank = view_bank
        self.txns = txns.set_index("tx_id", drop=False)
        self.scores = scores.set_index("tx_id")
        self.criteria = criteria or CriteriaIndex(txns, view_bank=view_bank)
        self.related = related or RelatedIndex(txns)
        self.data_start = pd.Timestamp(txns["timestamp"].min())
        # CriteriaIndex 행 번호는 입력 순서 위치이므로 같은 순서의 배열로 바로 읽는다
        self._usd = txns["amount_usd"].to_numpy(dtype=float)

    def _tx(self, tx_id: str) -> dict:
        t = self.txns.loc[tx_id]
        out = {}
        for col in SERVE_TXN_COLUMNS:
            v = t[col]
            if col == "timestamp":
                out[col] = _iso(v)
            elif col in ("amount_paid", "amount_received", "amount_usd"):
                out[col] = float(v)
            else:
                out[col] = str(v)
        return out

    def build(self, tx_id: str, as_of: pd.Timestamp) -> dict:
        """KeyError: 없는 거래이거나 점수 파일에 없는 거래. NotVisible: as_of 이전에 일어나지 않은 거래."""
        if tx_id not in self.scores.index or tx_id not in self.txns.index:
            raise KeyError(tx_id)
        anchor = self.txns.loc[tx_id]
        tx_time = pd.Timestamp(anchor["timestamp"])
        if tx_time > as_of:
            raise NotVisible(tx_id)
        sc = self.scores.loc[tx_id]

        explained = self.criteria.explain(tx_id)
        criteria = [{"id": c["id"], "met": c["met"],
                     "values": {k: (v if isinstance(v, int) else _num(v)) for k, v in c["values"].items()},
                     "evidence_tx_ids": [self.criteria.tx_id_at(r) for r in c["evidence_rows"][-EVIDENCE_LIMIT:]]}
                    for c in explained]

        return {
            "view_bank": self.view_bank,
            "case_id": f"C-{tx_time:%Y%m%d}-{tx_id}",
            "as_of": _iso(as_of),
            "tx_time": _iso(tx_time),
            "target": self._tx(tx_id),
            "score": float(sc["score"]),
            "rank_in_day": int(sc["rank_in_day"]),
            "model_run_id": str(sc["model_run_id"]),
            "criteria": criteria,
            "related": self._related(tx_id, anchor, tx_time, as_of, criteria),
            "aggregates": self._aggregates(tx_id, anchor, tx_time),
            "unknowns": self._unknowns(anchor, tx_time, explained) + _capped_notes(explained),
            "criteria_version": CRITERIA_VERSION,
        }

    def _related(self, tx_id, anchor, tx_time, as_of, criteria) -> list[dict]:
        anchor_accts = {anchor["sender"], anchor["receiver"]}
        out, seen = [], set()
        for item in self.related.related(tx_id, as_of, self.settings).items:
            tx = self._tx(item.tx_id)
            ts = pd.Timestamp(tx["timestamp"])
            if tx["receiver"] in anchor_accts and tx["sender"] not in anchor_accts:
                direction = "in"
            elif tx["sender"] in anchor_accts:
                direction = "out"
            else:  # 2단계 연결은 기준 거래보다 앞서면 들어온 쪽, 뒤면 나간 쪽으로 본다
                direction = "in" if ts <= tx_time else "out"
            out.append({"tx": tx, "hop": item.hop, "direction": direction, "method": item.method,
                        "relation": item.relation, "after_target": bool(ts > tx_time)})
            seen.add(item.tx_id)

        # ③ 근거 거래는 관련 거래 범위 · 순위와 상관없이 넣는다 (명세 §2). 모두 기준 거래 이전이다.
        chain = next(c for c in criteria if c["id"] == 3)["evidence_tx_ids"]
        for depth, chain_tx in enumerate(chain, start=1):
            if chain_tx in seen:
                continue
            out.append({"tx": self._tx(chain_tx), "hop": depth, "direction": "in",
                        "method": "criterion_chain",
                        "relation": f"③ 연쇄 이동 근거 {depth}단계 입금",
                        "after_target": False})
            seen.add(chain_tx)
        return out

    def _aggregates(self, tx_id, anchor, tx_time) -> dict:
        """심사 기준 ①·②와 같은 창 [tx_time − 24h, tx_time이 든 분의 시작), 기준 거래 자신 제외."""
        ix = self.criteria
        row = ix.row_of(tx_id)
        end = tx_time.value
        start = end - WINDOW.value
        out = {}
        for name, account, incoming in (("sender_out", anchor["sender"], False),
                                        ("sender_in", anchor["sender"], True),
                                        ("receiver_in", anchor["receiver"], True)):
            rows = ix.account_window(account, incoming=incoming, start=start, end=end, exclude_row=row)
            out[f"{name}_24h_count"] = int(len(rows))
            out[f"{name}_24h_usd_sum"] = float(np.nansum(self._usd[rows])) if len(rows) else 0.0
        return out

    def _unknowns(self, anchor, tx_time, explained) -> list[str]:
        out = list(_ALWAYS_UNKNOWN)
        start = _iso(self.data_start)
        if tx_time - WINDOW < self.data_start:
            out.append(f"데이터가 {start}부터라 24시간 창 중 그 이전 구간은 확인할 수 없음")
        prior = next(c for c in explained if c["id"] == 4)["values"]["n_prior_sends"]
        if prior < MIN_PRIOR_SENDS:
            out.append(f"④ 금액 급증: {start} 이후 이전 송금이 {prior}건뿐이라 판단할 수 없음"
                       f"({MIN_PRIOR_SENDS}건 이상 필요)")
        else:
            out.append(f"④ 금액 급증: 이전 송금 {prior}건({start} 이후)만 비교함")
        if self.view_bank is not None:
            # 템플릿 의견은 숫자 든 문장을 빼므로(review_assist) 은행 번호 · 기준 번호 없이 쓴다
            out.append(_VIEW_UNKNOWN)
            met = {c["id"]: c["met"] for c in explained}
            if met[3] is None:
                out.append("연쇄 이동: 거슬러 올라간 계좌 중 다른 은행 계좌가 있어 그 앞 거래를 이 은행에서 확인할 수 없어 판단하지 않음")
            if met[5] is None:
                out.append("여러 계좌에서 모임: 받는 계좌가 다른 은행 계좌라 이 은행에서 보이는 송금만 셌고 판단하지 않음")
        return out


_CRITERION_NAMES = {1: "① 분산 송금", 2: "② 입금 후 송금", 3: "③ 연쇄 이동", 4: "④ 금액 급증", 5: "⑤ 여러 계좌에서 모임"}


def _capped_notes(explained) -> list[str]:
    return [f"{_CRITERION_NAMES[c['id']]}: 근거 거래 {len(c['evidence_rows']):,}건 중 이번 거래에 가까운 "
            f"{EVIDENCE_LIMIT}건만 붙임(판정 값은 전체로 계산)"
            for c in explained if len(c["evidence_rows"]) > EVIDENCE_LIMIT]
