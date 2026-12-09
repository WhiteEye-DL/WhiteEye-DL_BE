"""관련 거래(근거) · 허브 계좌 · 관측 연결 묶음.

관련 거래는 「보이는 시각으로 먼저 자르고 → 상위 M건」 순서다. 거꾸로 하면 미래 거래가
자리를 차지했다가 잘려 근거가 비게 된다(통과 조건 ②).
"""
from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
import pandas as pd

from .config import Settings


class NotVisible(Exception):
    """기준 거래가 아직 보이는 시각 이후다."""


@dataclass(frozen=True)
class RelatedItem:
    tx_id: str
    rank: int
    hop: int
    relation: str
    method: str


@dataclass(frozen=True)
class Related:
    items: list[RelatedItem]
    n_more: int
    visible_until: pd.Timestamp


def relation_label(anchor, row, hop: int) -> str:
    if hop >= 2:
        return "2단계 연결"
    if row["receiver"] == anchor["sender"]:
        return "보낸 계좌로 들어온 돈"
    if row["sender"] == anchor["sender"]:
        return "보낸 계좌가 보낸 다른 돈"
    if row["sender"] == anchor["receiver"]:
        return "받은 계좌가 다시 보낸 돈"
    return "받은 계좌로 들어온 다른 돈"


class RelatedIndex:
    def __init__(self, txns: pd.DataFrame):
        t = txns.sort_values(["timestamp", "tx_id"], kind="mergesort").reset_index(drop=True)
        self.t = t
        self.ts = t["timestamp"].to_numpy()
        self.pos_of = {tx: i for i, tx in enumerate(t["tx_id"])}
        # 허브 계좌는 닿는 행이 수만 개라 행마다 DataFrame에 묻지 않고 배열로 읽는다
        self.snd = t["sender"].to_numpy()
        self.rcv = t["receiver"].to_numpy()
        by_acct: dict[str, list[int]] = {}
        for i, (s, r) in enumerate(zip(t["sender"], t["receiver"])):
            by_acct.setdefault(s, []).append(i)
            if r != s:
                by_acct.setdefault(r, []).append(i)
        # 행 위치는 timestamp 순으로 쌓였으므로 이미 정렬돼 있다
        self.by_acct = {a: np.asarray(v, dtype=np.int64) for a, v in by_acct.items()}

    def _touching(self, account: str, lo, hi) -> np.ndarray:
        rows = self.by_acct.get(account)
        if rows is None:
            return np.empty(0, dtype=np.int64)
        ts = self.ts[rows]
        a, b = np.searchsorted(ts, lo, "left"), np.searchsorted(ts, hi, "right")
        return rows[a:b]

    def related(self, tx_id: str, visible_until: pd.Timestamp, settings: Settings) -> Related:
        if tx_id not in self.pos_of:
            raise KeyError(tx_id)
        p = self.pos_of[tx_id]
        anchor = self.t.iloc[p]
        t0 = anchor["timestamp"]
        if t0 > visible_until:
            raise NotVisible(tx_id)
        lo = np.datetime64(t0 - settings.window)
        hi = np.datetime64(min(t0 + settings.window, visible_until))

        hop_of: dict[int, int] = {}
        visited = {anchor["sender"], anchor["receiver"]}
        frontier = set(visited)
        for hop in range(1, settings.hops + 1):
            nxt: set[str] = set()
            for acct in frontier:
                for i in self._touching(acct, lo, hi).tolist():
                    if i == p or i in hop_of:
                        continue
                    hop_of[i] = hop
                    for other in (self.snd[i], self.rcv[i]):
                        if other not in visited:
                            nxt.add(other)
            visited |= nxt
            frontier = nxt

        if not hop_of:
            return Related([], 0, visible_until)
        rows = self.t.loc[list(hop_of)].assign(hop=[hop_of[i] for i in hop_of])
        rows = rows.sort_values(["hop", "amount_usd", "timestamp", "tx_id"],
                                ascending=[True, False, True, True], kind="mergesort")
        top = rows.head(settings.related_limit)
        items = [RelatedItem(tx_id=r.tx_id, rank=n + 1, hop=int(r.hop),
                             relation=relation_label(anchor, r._asdict(), int(r.hop)),
                             method="simple_direct" if r.hop == 1 else "simple_hop")
                 for n, r in enumerate(top.itertuples(index=False))]
        return Related(items, max(0, len(rows) - settings.related_limit), visible_until)


def hub_accounts(txns: pd.DataFrame, day: str, top_pct: float) -> frozenset[str]:
    d = txns[txns["day"] == day]
    deg = pd.concat([d["sender"], d["receiver"]]).value_counts()
    n = math.floor(len(deg) * top_pct)
    if n <= 0:
        return frozenset()
    deg = deg.rename_axis("acct").reset_index(name="n").sort_values(["n", "acct"], ascending=[False, True])
    return frozenset(deg["acct"].head(n))


def clusters(queue_ids: list[str], related: dict[str, list[str]], txns: pd.DataFrame,
             hubs: frozenset[str]) -> dict[str, str]:
    parent: dict[str, str] = {}

    def find(x: str) -> str:
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    pair = txns.set_index("tx_id")[["sender", "receiver"]]
    involved = set(queue_ids) | {t for ts in related.values() for t in ts}
    for tx in involved:
        if tx not in pair.index:
            continue
        s, r = pair.at[tx, "sender"], pair.at[tx, "receiver"]
        if s not in hubs and r not in hubs:
            parent[find(s)] = find(r)

    out: dict[str, str] = {}
    label_of: dict[str, str] = {}
    for tx in queue_ids:
        s, r = pair.at[tx, "sender"], pair.at[tx, "receiver"]
        key = find(s) if s not in hubs else (find(r) if r not in hubs else f"solo:{tx}")
        if key not in label_of:
            label_of[key] = f"G{len(label_of) + 1}"
        out[tx] = label_of[key]
    return out
