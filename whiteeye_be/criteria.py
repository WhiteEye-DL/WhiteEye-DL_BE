"""심사 기준 ①~⑤를 계좌별 거래 시각 색인으로 계산한다.

경계 조건(이재혁 동의 2026-12-10, 공통 명세 D-D3):
- 24시간 창은 [t − 24h, t가 든 분의 시작). 데이터 시각이 분 단위라 같은 분 거래는 앞뒤를 알 수 없어 뺀다.
  ③ 연쇄 · ④ 이력도 같은 분 거래를 쓰지 않는다(미래 정보 차단).
- ② 입금 후 송금은 USD 환산값(`amount_usd`)으로 비교한다. 칸이 없으면(단위 테스트용 원 입력) 원래 금액.
- ④ 금액 급증은 이전 송금이 3건 미만이면 판단 불가(`met=None`) — 목록 표시(for_tx)에는 넣지 않는다.
- ⑤ 여러 계좌에서 모임: 받는 계좌로 24시간 안에 서로 다른 3곳 이상이 송금(이번 보내는 계좌 포함).
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

WINDOW = pd.Timedelta(hours=24)
MINUTE = pd.Timedelta(minutes=1).value
MIN_PRIOR_SENDS = 3   # ④ 비교에 필요한 이전 송금 수


def cut_of(ts: int) -> int:
    """t가 든 분의 시작. 창의 끝(이 시각 미만만 씀)."""
    return ts - ts % MINUTE


@dataclass(frozen=True, slots=True)
class _Timeline:
    rows: np.ndarray
    times: np.ndarray

    def window(self, start: int, end: int, *, include_end: bool = False) -> np.ndarray:
        first = self.times.searchsorted(start, side="left")
        last = self.times.searchsorted(end, side="right" if include_end else "left")
        return self.rows[first:last]

    def before(self, end: int) -> np.ndarray:
        return self.rows[:self.times.searchsorted(end, side="left")]


_EMPTY = _Timeline(np.empty(0, dtype=np.intp), np.empty(0, dtype=np.int64))


class CriteriaIndex:
    """거래 ID와 송수신 이력을 한 번 색인해 여러 거래의 기준 계산에 사용한다."""

    def __init__(self, txns: pd.DataFrame):
        self._times = txns["timestamp"].to_numpy(dtype="datetime64[ns]").astype(np.int64)
        self._tx_ids = txns["tx_id"].to_numpy()
        self._sender = txns["sender"].to_numpy()
        self._receiver = txns["receiver"].to_numpy()
        self._paid = txns["amount_paid"].to_numpy(dtype=float)
        self._received = txns["amount_received"].to_numpy(dtype=float)
        usd = txns["amount_usd"] if "amount_usd" in txns else txns["amount_paid"]
        self._usd = usd.to_numpy(dtype=float)
        self._by_id = {}
        for row, tx_id in enumerate(self._tx_ids):
            self._by_id.setdefault(tx_id, row)

        order = np.argsort(self._times, kind="stable")
        accounts = txns[["sender", "receiver"]].iloc[order]
        self._outgoing = self._timelines(accounts.groupby("sender", sort=False).indices, order)
        self._incoming = self._timelines(accounts.groupby("receiver", sort=False).indices, order)

    def _timelines(self, groups: dict, order: np.ndarray) -> dict:
        timelines = {}
        for account, positions in groups.items():
            rows = order[positions]
            timelines[account] = _Timeline(rows, self._times[rows])
        return timelines

    def _has_chain(self, account: str, before: int, start: int, remaining: int) -> bool:
        incoming = self._incoming.get(account, _EMPTY).window(start, before)
        for row in incoming[::-1]:
            sender = self._sender[row]
            if sender != account and (remaining == 1 or self._has_chain(
                sender, self._times[row], start, remaining - 1,
            )):
                return True
        return False

    def for_tx(self, tx_id: str) -> list[int]:
        """해당하는 기준 번호(판단 불가는 빼고). explain의 met=True와 같다."""
        row = self._by_id[tx_id]
        ts = int(self._times[row])
        start, cut = ts - WINDOW.value, cut_of(ts)
        sender, receiver = self._sender[row], self._receiver[row]
        outgoing = self._outgoing.get(sender, _EMPTY)

        result = []
        sent = outgoing.window(start, cut)
        if len(set(self._receiver[sent]) | {receiver}) >= 3:
            result.append(1)

        # 기존 합산 순서와 같게 원본 행 순으로 더한다.
        received = np.sort(self._incoming.get(sender, _EMPTY).window(start, cut))
        if np.nansum(self._usd[received]) >= 0.5 * self._usd[row]:
            result.append(2)

        if self._has_chain(sender, cut, start, remaining=3):
            result.append(3)

        # ④는 기간 제한 없이 같은 분 앞의 송금만 사용한다.
        history = self._paid[outgoing.before(cut)]
        history = history[~np.isnan(history)]
        if history.size >= MIN_PRIOR_SENDS and self._paid[row] >= 5 * np.median(history):
            result.append(4)

        if self._n_senders(receiver, sender, start, cut)[0] >= 3:
            result.append(5)
        return result

    def _n_senders(self, receiver: str, sender: str, start: int, cut: int) -> tuple[int, np.ndarray]:
        rows = self._incoming.get(receiver, _EMPTY).window(start, cut)
        rows = rows[self._sender[rows] != receiver]
        return len(set(self._sender[rows]) | {sender}), rows

    # ---- CaseFacts용 설명: for_tx와 같은 창 · 같은 판정에 값과 근거 거래를 붙인다 ----

    def row_of(self, tx_id: str) -> int:
        return self._by_id[tx_id]

    def tx_id_at(self, row: int) -> str:
        return str(self._tx_ids[row])

    def account_window(self, account: str, *, incoming: bool, start: int, end: int,
                       exclude_row: int | None = None) -> np.ndarray:
        """[start, end가 든 분의 시작) 안에서 그 계좌가 받거나 보낸 행 (①·②와 같은 창)."""
        timelines = self._incoming if incoming else self._outgoing
        rows = timelines.get(account, _EMPTY).window(start, cut_of(end))
        return rows if exclude_row is None else rows[rows != exclude_row]

    def _chain_path(self, account: str, before: int, start: int, remaining: int) -> list[int] | None:
        """_has_chain과 같은 순서로 찾고, 찾은 경로(가까운 입금부터)를 돌려준다."""
        incoming = self._incoming.get(account, _EMPTY).window(start, before)
        for row in incoming[::-1]:
            sender = self._sender[row]
            if sender == account:
                continue
            if remaining == 1:
                return [int(row)]
            rest = self._chain_path(sender, self._times[row], start, remaining - 1)
            if rest is not None:
                return [int(row)] + rest
        return None

    def explain(self, tx_id: str) -> list[dict]:
        """기준 ①~⑤ 각각의 met(True · False · None=판단 불가) · values · 근거 행. met=True는 for_tx와 같다."""
        row = self._by_id[tx_id]
        ts = int(self._times[row])
        start, cut = ts - WINDOW.value, cut_of(ts)
        sender, receiver = self._sender[row], self._receiver[row]
        paid, usd = float(self._paid[row]), float(self._usd[row])

        sent = self.account_window(sender, incoming=False, start=start, end=ts, exclude_row=row)
        n_receivers = len(set(self._receiver[sent]) | {receiver})

        received = np.sort(self.account_window(sender, incoming=True, start=start, end=ts,
                                               exclude_row=row))
        recv_usd = float(np.nansum(self._usd[received]))

        chain: list[int] = []
        for depth in (3, 2, 1):
            chain = self._chain_path(sender, cut, start, depth) or []
            if chain:
                break

        history = self._paid[self._outgoing.get(sender, _EMPTY).before(cut)]
        history = history[~np.isnan(history)]
        median = float(np.median(history)) if history.size else None
        surge = None if history.size < MIN_PRIOR_SENDS else bool(paid >= 5 * median)

        n_senders, fan_in = self._n_senders(receiver, sender, start, cut)

        return [
            {"id": 1, "met": n_receivers >= 3, "values": {"n_receivers": n_receivers},
             "evidence_rows": self._by_time(sent)},
            {"id": 2, "met": bool(recv_usd >= 0.5 * usd),
             "values": {"recv_usd_24h": recv_usd, "amount_usd": usd,
                        "recv_ratio": None if usd == 0 else recv_usd / usd},
             "evidence_rows": self._by_time(received)},
            {"id": 3, "met": len(chain) == 3, "values": {"chain_depth": len(chain)},
             "evidence_rows": chain if len(chain) == 3 else []},
            {"id": 4, "met": surge,
             "values": {"n_prior_sends": int(history.size), "prior_median_paid": median,
                        "paid_to_median_ratio": None if not median else paid / median},
             "evidence_rows": []},
            {"id": 5, "met": n_senders >= 3, "values": {"n_senders_to_receiver": n_senders},
             "evidence_rows": self._by_time(fan_in)},
        ]

    def _by_time(self, rows: np.ndarray) -> list[int]:
        return sorted((int(r) for r in rows), key=lambda r: (self._times[r], self._tx_ids[r]))


def criteria_for(txns: pd.DataFrame, tx_id: str) -> list[int]:
    return CriteriaIndex(txns).for_tx(tx_id)
