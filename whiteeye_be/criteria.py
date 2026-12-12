"""심사 기준 ①~⑤를 계좌별 거래 시각 색인으로 계산한다.

경계 조건(이재혁 동의 2026-12-10, 공통 명세 D-D3):
- 24시간 창은 [t − 24h, t가 든 분의 시작). 데이터 시각이 분 단위라 같은 분 거래는 앞뒤를 알 수 없어 뺀다.
  ③ 연쇄 · ④ 이력도 같은 분 거래를 쓰지 않는다(미래 정보 차단).
- ①·②·④·⑤ 집계에서는 자기 이체를 빼고, ②·④ 금액 비교는 USD 환산값을 사용한다.
- ④ 금액 급증은 USD로 비교할 이전 송금이 3건 미만이거나 이번 송금의 환산값이 없으면 판단 불가다.
- ⑤ 여러 계좌에서 모임: 받는 계좌로 24시간 안에 서로 다른 3곳 이상이 송금(이번 보내는 계좌 포함).

은행 시야(view_bank, 공통 명세 D-F6): 거래는 그 은행이 관여한 것만 들어온다. 그 은행 계좌(보낸 은행 또는 받은 은행이
view_bank인 쪽의 계좌)는 입출금이 다 보이지만, 다른 은행 계좌는 그 은행과 주고받은 거래만 보인다.
- ③ 보이는 거래로 3단계를 찾으면 true. 못 찾았는데 거슬러 올라간 길에 다른 은행 계좌가 있으면(그 앞 입금이 다 보이지
  않음) null, 길이 모두 그 은행 계좌면 false.
- ⑤ 보이는 송금 계좌만 센다. 3곳 이상이면 true, 아니면 받는 계좌가 그 은행 계좌일 때 false, 다른 은행 계좌면 null.
- ①·②·④는 보내는 계좌 자신의 거래라 정의 그대로 계산한다(for_tx는 met=true만 모으므로 null은 빠진다).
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

    def __init__(self, txns: pd.DataFrame, view_bank: str | None = None):
        self.view_bank = view_bank
        self._own: set | None = None
        if view_bank is not None:
            own_out = txns.loc[txns["from_bank"] == view_bank, "sender"]
            own_in = txns.loc[txns["to_bank"] == view_bank, "receiver"]
            self._own = set(own_out) | set(own_in)
        self._times = txns["timestamp"].to_numpy(dtype="datetime64[ns]").astype(np.int64)
        self._tx_ids = txns["tx_id"].to_numpy()
        self._sender = txns["sender"].to_numpy()
        self._receiver = txns["receiver"].to_numpy()
        usd = txns["amount_usd"] if "amount_usd" in txns else txns["amount_paid"]
        self._usd = usd.to_numpy(dtype=float)
        self._external = self._sender != self._receiver
        self._valid_usd = np.isfinite(self._usd)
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
                sender, cut_of(int(self._times[row])), start, remaining - 1,
            )):
                return True
        return False

    def _hidden(self, account) -> bool:
        """은행 시야에서 다른 은행 계좌 — 그 계좌의 입출금이 다 보이지 않는다."""
        return self._own is not None and account not in self._own

    def _chain_cut(self, account: str, before: int, start: int, remaining: int) -> bool:
        """보이는 거래로 사슬을 못 찾았을 때, 거슬러 올라간 길에 앞 거래가 안 보이는 다른 은행 계좌가 있는가."""
        if self._hidden(account):
            return True
        if remaining == 1:  # 그 은행 계좌라 입금이 다 보이는데 사슬이 없음
            return False
        for row in self._incoming.get(account, _EMPTY).window(start, before)[::-1]:
            sender = self._sender[row]
            if sender != account and self._chain_cut(sender, cut_of(int(self._times[row])), start, remaining - 1):
                return True
        return False

    def for_tx(self, tx_id: str) -> list[int]:
        """해당하는 기준 번호(판단 불가는 빼고). explain의 met=True와 같다."""
        row = self._by_id[tx_id]
        ts = int(self._times[row])
        start, cut = ts - WINDOW.value, cut_of(ts)
        sender, receiver = self._sender[row], self._receiver[row]
        result = []
        if self._n_receivers(sender, receiver, start, cut)[0] >= 3:
            result.append(1)

        received = self._inbound_usd_rows(sender, start, cut)
        if self._valid_usd[row] and self._usd[received].sum() >= 0.5 * self._usd[row]:
            result.append(2)

        if self._has_chain(sender, cut, start, remaining=3):
            result.append(3)

        # ④는 기간 제한 없이 같은 분 앞의 송금만 사용한다.
        history = self._prior_usd(sender, cut)
        if self._valid_usd[row] and history.size >= MIN_PRIOR_SENDS and self._usd[row] >= 5 * np.median(history):
            result.append(4)

        if self._n_senders(receiver, sender, start, cut)[0] >= 3:
            result.append(5)
        return result

    def _n_receivers(self, sender: str, receiver: str, start: int, cut: int) -> tuple[int, np.ndarray]:
        rows = self._outgoing.get(sender, _EMPTY).window(start, cut)
        rows = rows[self._external[rows]]
        receivers = set(self._receiver[rows])
        if sender != receiver:
            receivers.add(receiver)
        return len(receivers), rows

    def _inbound_usd_rows(self, account: str, start: int, cut: int) -> np.ndarray:
        rows = self._incoming.get(account, _EMPTY).window(start, cut)
        # 기존 합산 순서와 같게 원본 행 순으로 더한다.
        return np.sort(rows[self._external[rows] & self._valid_usd[rows]])

    def _prior_usd(self, sender: str, cut: int) -> np.ndarray:
        rows = self._outgoing.get(sender, _EMPTY).before(cut)
        return self._usd[rows[self._external[rows] & self._valid_usd[rows]]]

    def _n_senders(self, receiver: str, sender: str, start: int, cut: int) -> tuple[int, np.ndarray]:
        rows = self._incoming.get(receiver, _EMPTY).window(start, cut)
        rows = rows[self._external[rows]]
        senders = set(self._sender[rows])
        if sender != receiver:
            senders.add(sender)
        return len(senders), rows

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
            rest = self._chain_path(sender, cut_of(int(self._times[row])), start, remaining - 1)
            if rest is not None:
                return [int(row)] + rest
        return None

    def explain(self, tx_id: str) -> list[dict]:
        """기준 ①~⑤ 각각의 met(True · False · None=판단 불가) · values · 근거 행. met=True는 for_tx와 같다."""
        row = self._by_id[tx_id]
        ts = int(self._times[row])
        start, cut = ts - WINDOW.value, cut_of(ts)
        sender, receiver = self._sender[row], self._receiver[row]
        usd = float(self._usd[row]) if self._valid_usd[row] else None
        n_receivers, sent = self._n_receivers(sender, receiver, start, cut)
        received = self._inbound_usd_rows(sender, start, cut)
        recv_usd = float(self._usd[received].sum())

        chain: list[int] = []
        for depth in (3, 2, 1):
            chain = self._chain_path(sender, cut, start, depth) or []
            if chain:
                break

        history = self._prior_usd(sender, cut)
        median = float(np.median(history)) if history.size else None
        surge = None
        if usd is not None and median is not None and history.size >= MIN_PRIOR_SENDS:
            surge = usd >= 5 * median

        n_senders, fan_in = self._n_senders(receiver, sender, start, cut)

        chain_met = len(chain) == 3
        if not chain_met and self._own is not None and self._chain_cut(sender, cut, start, 3):
            chain_met = None   # 다른 은행 구간에서 끊겨 판단 불가
        fan_in_met = n_senders >= 3
        if not fan_in_met and self._hidden(receiver):
            fan_in_met = None  # 받는 계좌가 다른 은행 계좌라 다른 송금이 안 보임

        return [
            {"id": 1, "met": n_receivers >= 3, "values": {"n_receivers": n_receivers},
             "evidence_rows": self._by_time(sent)},
            {"id": 2, "met": usd is not None and recv_usd >= 0.5 * usd,
             "values": {"recv_usd_24h": recv_usd, "amount_usd": usd,
                        "recv_ratio": recv_usd / usd if usd else None},
             "evidence_rows": self._by_time(received)},
            {"id": 3, "met": chain_met, "values": {"chain_depth": len(chain)},
             "evidence_rows": chain if len(chain) == 3 else []},
            {"id": 4, "met": surge,
             "values": {"n_prior_sends": int(history.size), "prior_median_usd": median,
                        "usd_to_median_ratio": usd / median if usd is not None and median else None},
             "evidence_rows": []},
            {"id": 5, "met": fan_in_met, "values": {"n_senders_to_receiver": n_senders},
             "evidence_rows": self._by_time(fan_in)},
        ]

    def _by_time(self, rows: np.ndarray) -> list[int]:
        return sorted((int(r) for r in rows), key=lambda r: (self._times[r], self._tx_ids[r]))


def criteria_for(txns: pd.DataFrame, tx_id: str) -> list[int]:
    return CriteriaIndex(txns).for_tx(tx_id)
