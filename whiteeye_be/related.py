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
    """계좌 → 닿는 거래. 계좌를 정수로 바꿔 한 단계의 계좌들을 한 번에 찾는다.

    계좌마다 따로 찾으면 허브 계좌의 2단계가 거래 하나에 수천 번이라, 은행 시야 500건 마감이 30초 넘게 걸렸다.
    """

    def __init__(self, txns: pd.DataFrame):
        t = txns.sort_values(["timestamp", "tx_id"], kind="mergesort").reset_index(drop=True)
        self.t = t
        self.ts = t["timestamp"].to_numpy()
        self.amount = t["amount_usd"].to_numpy(dtype=float)
        self.pos_of = {tx: i for i, tx in enumerate(t["tx_id"])}
        n = len(t)
        codes, _ = pd.factorize(pd.concat([t["sender"], t["receiver"]], ignore_index=True))
        self.snd, self.rcv = codes[:n].astype(np.int64), codes[n:].astype(np.int64)
        # (계좌, 행 위치) 순으로 늘어놓은 표. 행 위치가 시각순이라 계좌 하나 · 시간 구간 하나가 이어진 한 토막이 된다
        rows = np.arange(n, dtype=np.int64)
        other = self.rcv != self.snd            # 자기 이체는 한 번만
        self._n = max(n, 1)
        self._keys = np.sort(np.concatenate([self.snd * self._n + rows, (self.rcv * self._n + rows)[other]]))

    def _touching(self, accounts: np.ndarray, lo: int, hi: int) -> np.ndarray:
        """accounts 중 하나라도 닿는 행 위치 [lo, hi) — 중복 없이"""
        a = np.searchsorted(self._keys, accounts * self._n + lo, "left")
        b = np.searchsorted(self._keys, accounts * self._n + hi, "left")
        size = b - a
        at = np.repeat(a - np.concatenate([[0], np.cumsum(size)[:-1]]), size) + np.arange(size.sum())
        return np.unique(self._keys[at] % self._n)

    def related(self, tx_id: str, visible_until: pd.Timestamp, settings: Settings) -> Related:
        if tx_id not in self.pos_of:
            raise KeyError(tx_id)
        p = self.pos_of[tx_id]
        anchor = self.t.iloc[p]
        t0 = anchor["timestamp"]
        if t0 > visible_until:
            raise NotVisible(tx_id)
        lo = int(np.searchsorted(self.ts, np.datetime64(t0 - settings.window), "left"))
        hi = int(np.searchsorted(self.ts, np.datetime64(min(t0 + settings.window, visible_until)), "right"))

        visited = frontier = np.unique([self.snd[p], self.rcv[p]])
        found = np.array([p], dtype=np.int64)          # 기준 거래는 결과에서 뺀다
        rows, hops = [], []
        for hop in range(1, settings.hops + 1):
            if not len(frontier):
                break
            new = np.setdiff1d(self._touching(frontier, lo, hi), found, assume_unique=True)
            rows.append(new)
            hops.append(np.full(len(new), hop))
            found = np.concatenate([found, new])
            frontier = np.setdiff1d(np.concatenate([self.snd[new], self.rcv[new]]), visited)
            visited = np.concatenate([visited, frontier])

        row = np.concatenate(rows) if rows else np.empty(0, dtype=np.int64)
        if not len(row):
            return Related([], 0, visible_until)
        hop_of = np.concatenate(hops)
        # 단계 → 금액 큰 순 → 시각 → tx_id. 행 위치가 이미 (시각, tx_id) 순이다
        top = np.lexsort((row, -self.amount[row], hop_of))[:settings.related_limit]
        items = []
        for rank, (r, hop) in enumerate(zip(self.t.iloc[row[top]].to_dict("records"), hop_of[top].tolist()), 1):
            items.append(RelatedItem(tx_id=r["tx_id"], rank=rank, hop=hop, relation=relation_label(anchor, r, hop),
                                     method="simple_direct" if hop == 1 else "simple_hop"))
        return Related(items, max(0, len(row) - settings.related_limit), visible_until)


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
