"""재생 엔진 — 재생 시계 t를 들고, 목록 · 건수는 매번 「t까지의 거래」로 새로 계산한다.

그래서 속도를 바꾸거나 중간부터 시작해도 같은 t면 같은 화면, 같은 확정 목록이 나온다.
쌓아 두는 상태(seen_queue, first_seen)는 화면 표시용이고 목록 계산에는 쓰지 않는다.
"""
from __future__ import annotations

from datetime import datetime

import numpy as np
import pandas as pd

from .close import DayClose, close_day, day_end
from .config import SPEEDS, Settings
from .contracts import Serving
from .queue import counts, rule_outside, top_k
from .related import RelatedIndex

LIST_LIMIT = 50
DEFAULT_SPEED = 10


def _iso(ts: pd.Timestamp) -> str:
    return pd.Timestamp(ts).isoformat()


class ReplayEngine:
    def __init__(self, serving: Serving, index: RelatedIndex, settings: Settings):
        self.s, self.index, self.settings = serving, index, settings
        self.days = sorted(serving.scores["day"].unique().tolist())
        self._reasons: dict[str, list[dict]] = {}
        for tx, rid, why in serving.rule_hits[["tx_id", "rule_id", "reason_text"]].itertuples(index=False):
            self._reasons.setdefault(tx, []).append({"rule_id": rid, "reason": why})
        self._ts_by_day = {d: np.sort(g.to_numpy()) for d, g in serving.txns.groupby("day")["timestamp"]}
        run_ids = serving.scores["model_run_id"].dropna().unique()
        self.model_run_id = str(run_ids[0]) if len(run_ids) else None
        self.day: str | None = None
        self.speed = DEFAULT_SPEED
        if self.days:
            self.load(self.days[0])

    # ---- 조작 ----
    def load(self, day: str, start: str | None = None) -> None:
        if day not in self.days:
            raise KeyError(day)
        self.day = day
        self.t = pd.Timestamp(day) + (pd.Timedelta(f"{start}:00") if start else pd.Timedelta(0))
        if self.t >= pd.Timestamp(day) + pd.Timedelta(days=1):
            raise ValueError(start)
        self.playing = False
        self.close: DayClose | None = None
        self.seen_queue: set[str] = set()
        self.first_seen: dict[str, datetime] = {}
        self._observe()

    def play(self) -> None:
        if self.close is None:
            self.playing = True

    def pause(self) -> None:
        self.playing = False

    def set_speed(self, minutes_per_sec: int) -> None:
        if minutes_per_sec not in SPEEDS:
            raise ValueError(minutes_per_sec)
        self.speed = minutes_per_sec

    def advance(self, real_seconds: float) -> list[str]:
        if not self.playing or self.close is not None:
            return []
        midnight = pd.Timestamp(self.day) + pd.Timedelta(days=1)
        self.t = min(self.t + pd.Timedelta(seconds=SPEEDS[self.speed] * real_seconds), midnight)
        if self.t >= midnight:
            self.close = close_day(self.s, self.index, self.day, self.settings)
            self.playing = False
            self._observe()
            return ["closed"]
        self._observe()
        return []

    # ---- 읽기 ----
    @property
    def cut(self) -> pd.Timestamp:
        return day_end(self.day) if self.close is not None else self.t

    def _queue(self) -> pd.DataFrame:
        if self.close is not None:
            return self.close.queue
        return top_k(self.s.scores, self.day, self.cut, self.settings.k)

    def _observe(self) -> None:
        now = datetime.now()
        for tx in self._queue()["tx_id"]:
            self.seen_queue.add(tx)
            self.first_seen.setdefault(tx, now)

    def row(self, r, closed: bool) -> dict:
        crit = getattr(r, "criteria", "") or ""
        cluster = getattr(r, "cluster_id", None) if closed else None
        return {
            "tx_id": r.tx_id, "timestamp": _iso(r.timestamp), "sender": r.sender, "receiver": r.receiver,
            "amount_usd": float(r.amount_usd), "payment_format": r.payment_format, "score": float(r.score),
            "rank": int(r.rank), "rule_hits": self._reasons.get(r.tx_id, []),
            "criteria": [int(c) for c in crit.split(";") if c],
            "cluster_id": cluster if isinstance(cluster, str) else None, "review": None,
        }

    def processed(self) -> int:
        ts = self._ts_by_day.get(self.day)
        return 0 if ts is None else int(np.searchsorted(ts, np.datetime64(self.cut), "right"))

    def snapshot(self) -> dict:
        closed = self.close is not None
        cut = self.cut
        q = self._queue()
        if closed:
            c, outside, n_clusters = self.close.counts, self.close.rule_outside, self.close.n_clusters
            dropped = sorted(self.seen_queue - set(q["tx_id"]))
        else:
            c = counts(self.s.scores, self.day, cut, self.settings.k)
            outside = rule_outside(self.s.scores, self.day, cut, self.settings.k)
            n_clusters, dropped = None, []
        recent = outside.sort_values(["timestamp", "tx_id"], ascending=False, kind="mergesort").head(LIST_LIMIT)
        return {
            "type": "snapshot", "day": self.day, "t": _iso(self.t),
            "processed_until": _iso(self.t), "lag_seconds": 0.0,  # Task 6b에서 Kafka watermark로 바뀜
            "playing": self.playing, "speed": self.speed, "closed": closed,
            "k": self.settings.k, "model_run_id": self.model_run_id, "processed": self.processed(),
            "queue_status": "confirmed" if closed else "provisional",
            "queue_top": [self.row(r, closed) for r in q.head(LIST_LIMIT).itertuples(index=False)],
            "n_rule_hits": c.n_rule_hits, "n_rule_in_queue": c.n_rule_in_queue, "n_rule_outside": c.n_rule_outside,
            "rule_outside_recent": [self.row(r, False) for r in recent.itertuples(index=False)],
            "n_clusters": n_clusters, "dropped": dropped,
        }
