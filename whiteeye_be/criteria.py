"""심사 기준 ①~④ — 거래 시각 이전 24시간만 본다(미래 정보 없음)."""
from __future__ import annotations

import pandas as pd

WINDOW = pd.Timedelta(hours=24)


def _prior(txns: pd.DataFrame, ts: pd.Timestamp, tx_id: str) -> pd.DataFrame:
    w = txns[(txns["timestamp"] >= ts - WINDOW) & (txns["timestamp"] <= ts)]
    return w[w["tx_id"] != tx_id]


def _chain_depth(txns: pd.DataFrame, account: str, before: pd.Timestamp, lo: pd.Timestamp,
                 depth: int = 0, limit: int = 3) -> int:
    """account로 들어온 돈을 시각 역순으로 따라간 최대 깊이(limit에서 멈춤)."""
    if depth >= limit:
        return depth
    inn = txns[(txns["receiver"] == account) & (txns["timestamp"] < before)
               & (txns["timestamp"] >= lo) & (txns["sender"] != account)]
    best = depth
    for _, r in inn.iterrows():
        best = max(best, _chain_depth(txns, r["sender"], r["timestamp"], lo, depth + 1, limit))
        if best >= limit:
            break
    return best


def criteria_for(txns: pd.DataFrame, tx_id: str) -> list[int]:
    row = txns.loc[txns["tx_id"] == tx_id].iloc[0]
    ts, s, amt = row["timestamp"], row["sender"], float(row["amount_paid"])
    prior = _prior(txns, ts, tx_id)
    out: list[int] = []
    sent = prior[prior["sender"] == s]
    # ① 분산 송금: 이번 거래 포함 서로 다른 받는 계좌 3곳 이상
    if len(set(sent["receiver"]) | {row["receiver"]}) >= 3:
        out.append(1)
    # ② 입금 후 송금: 24시간 안에 이번 금액의 50% 이상을 받음
    if prior.loc[prior["receiver"] == s, "amount_received"].sum() >= 0.5 * amt:
        out.append(2)
    # ③ 연쇄 이동: 시각 순서대로 이어진 3단계 이상이 보내는 계좌로 들어옴
    if _chain_depth(txns, s, ts, ts - WINDOW) >= 3:
        out.append(3)
    # ④ 금액 급증: 이전 송금(기간 제한 없음) 중앙값의 5배 이상
    hist = txns[(txns["sender"] == s) & (txns["timestamp"] < ts)]["amount_paid"]
    if len(hist) and amt >= 5 * float(hist.median()):
        out.append(4)
    return out
