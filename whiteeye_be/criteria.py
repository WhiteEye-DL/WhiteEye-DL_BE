"""심사 기준 ①~④를 계좌별 거래 시각 색인으로 계산한다."""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

WINDOW = pd.Timedelta(hours=24)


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
        row = self._by_id[tx_id]
        ts = int(self._times[row])
        start = ts - WINDOW.value
        sender, receiver = self._sender[row], self._receiver[row]
        paid = self._paid[row]
        outgoing = self._outgoing.get(sender, _EMPTY)
        incoming = self._incoming.get(sender, _EMPTY)

        result = []
        # ①·②는 현재와 같은 시각의 다른 거래까지 포함한다.
        sent = outgoing.window(start, ts, include_end=True)
        sent = sent[self._tx_ids[sent] != tx_id]
        if len(set(self._receiver[sent]) | {receiver}) >= 3:
            result.append(1)

        received = incoming.window(start, ts, include_end=True)
        # 기존 합산 순서와 같게 원본 행 순으로 더한다.
        received = np.sort(received[self._tx_ids[received] != tx_id])
        if np.nansum(self._received[received]) >= 0.5 * paid:
            result.append(2)

        if self._has_chain(sender, ts, start, remaining=3):
            result.append(3)

        # ④는 기간 제한 없이 현재 거래보다 앞선 송금만 사용한다.
        history = self._paid[outgoing.before(ts)]
        history = history[~np.isnan(history)]
        if history.size and paid >= 5 * np.median(history):
            result.append(4)

        return result


def criteria_for(txns: pd.DataFrame, tx_id: str) -> list[int]:
    return CriteriaIndex(txns).for_tx(tx_id)
