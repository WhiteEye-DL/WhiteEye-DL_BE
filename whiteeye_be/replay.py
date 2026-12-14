"""재생 엔진 — 재생 시계 t를 들고, 목록 · 건수는 「Kafka로 받은 행」으로 min(t, watermark)까지 계산한다.

- step(): t만 올린다. take_window(): 아직 안 보낸 (t_prev, t] 창을 내준다(보내기는 통로가 함)
- apply(msg): alerts 토픽에서 받은 메시지를 반영. 24:00 mark를 받으면 한 번만 마감
- 같은 t · 같은 받은 행이면 같은 화면, 같은 확정 목록 (속도 · 시작 시각과 무관)
"""
from __future__ import annotations

import dataclasses
import time
import uuid
from collections.abc import Callable
from datetime import datetime

import pandas as pd

from .close import DayClose, close_day, day_end
from .config import SPEEDS, Settings
from .contracts import FORBIDDEN_COLUMNS, SERVE_SCORE_COLUMNS, Serving
from .queue import counts, rule_outside, top_k
from .related import RelatedIndex
from .stream import Received

LIST_LIMIT = 50
DEFAULT_SPEED = 10
ROW_COLUMNS = [c for c in SERVE_SCORE_COLUMNS if c not in FORBIDDEN_COLUMNS]


def _iso(ts: pd.Timestamp) -> str:
    return pd.Timestamp(ts).isoformat()


class ReplayEngine:
    def __init__(self, serving: Serving, index: RelatedIndex, settings: Settings):
        self.s, self.index, self.settings = serving, index, settings
        self.days = sorted(serving.scores["day"].unique().tolist())
        self._reasons: dict[str, list[dict]] = {}
        for tx, rid, why in serving.rule_hits[["tx_id", "rule_id", "reason_text"]].itertuples(index=False):
            self._reasons.setdefault(tx, []).append({"rule_id": rid, "reason": why})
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
        t = pd.Timestamp(day) + (pd.Timedelta(f"{start}:00") if start else pd.Timedelta(0))
        if t >= pd.Timestamp(day) + pd.Timedelta(days=1):
            raise ValueError(start)
        self.day, self.t = day, t
        self.load_id = uuid.uuid4().hex[:12]
        self.playing = False
        self.close: DayClose | None = None
        self.received = Received()
        self.sent_until = pd.Timestamp(day) - pd.Timedelta(microseconds=1)
        self.seq = 0
        self._sent_at: dict[int, float] = {}   # 창 seq → 보낸 실제 시각
        self._acked = 0
        self.seen_queue: set[str] = set()
        self.first_seen: dict[str, datetime] = {}

    @property
    def midnight(self) -> pd.Timestamp:
        return pd.Timestamp(self.day) + pd.Timedelta(days=1)

    def play(self) -> None:
        if self.close is None and self.t < self.midnight:
            self.playing = True

    def pause(self) -> None:
        self.playing = False

    def set_speed(self, minutes_per_sec: int) -> None:
        if minutes_per_sec not in SPEEDS:
            raise ValueError(minutes_per_sec)
        self.speed = minutes_per_sec

    def step(self, real_seconds: float) -> None:
        if not self.playing or self.close is not None:
            return
        self.t = min(self.t + pd.Timedelta(seconds=SPEEDS[self.speed] * real_seconds), self.midnight)
        if self.t >= self.midnight:
            self.playing = False  # 마감은 24:00 mark를 받은 뒤

    def take_window(self) -> tuple[str, str, pd.Timestamp, pd.Timestamp, int] | None:
        if self.t <= self.sent_until:
            return None
        self.seq += 1
        self._sent_at[self.seq] = time.time()
        w = (self.load_id, self.day, self.sent_until, self.t, self.seq)
        self.sent_until = self.t
        return w

    def apply(self, msg: dict) -> list[str]:
        if not self.receive(msg):
            return []
        return self.finish_close(self.load_id, self.close_job()())

    def receive(self, msg: dict) -> bool:
        """메시지 하나 반영. 그날 24:00까지 다 받아 이제 마감할 차례면 True"""
        if msg.get("load") != self.load_id:
            return False                               # 이전 재생의 늦은 메시지
        self.received.apply(msg)
        if msg["kind"] != "mark":
            return False
        self._acked = max(self._acked, int(msg["seq"]))
        for s in [s for s in self._sent_at if s <= self._acked]:
            del self._sent_at[s]
        if self.close is None and self.received.watermark is not None and self.received.watermark >= self.midnight:
            return True
        self._observe()
        return False

    def close_job(self) -> Callable[[], DayClose]:
        """마감 계산 하나. 쓸 값을 여기서 다 잡아 두므로 다른 스레드에서 돌려도 된다"""
        serving, index, day, settings = self._serving_received(), self.index, self.day, self.settings
        return lambda: close_day(serving, index, day, settings)

    def finish_close(self, load_id: str, close: DayClose) -> list[str]:
        if load_id != self.load_id:
            return []                                  # 계산하는 사이 다시 불러왔다
        self.close = close
        self.playing = False
        self._observe()
        return ["closed"]

    # ---- 읽기 ----
    @property
    def watermark(self) -> pd.Timestamp:
        w = self.received.watermark
        return pd.Timestamp(self.day) - pd.Timedelta(microseconds=1) if w is None else w

    @property
    def cut(self) -> pd.Timestamp:
        """화면 · 근거에 쓸 수 있는 마지막 시각 = min(t, watermark). 마감 후엔 그날 끝.

        t가 24:00에 닿고 마감 계산이 끝나기 전에도 그날 끝을 넘지 않는다(다음 날 00:00 거래를 안 보이게).
        """
        end = day_end(self.day)
        if self.close is not None:
            return end
        return min(self.t, self.watermark, end)

    def lag_seconds(self, now: float | None = None) -> float:
        """처리 지연(실제 초) = 아직 mark가 안 돌아온 가장 오래된 창을 보낸 뒤 흐른 시간. 다 돌아왔으면 0.

        mark를 받을 때만 재면 통로가 멈췄을 때(scorer 장애) 지연이 안 보이므로, 틱마다 이 값을 잰다.
        """
        if not self._sent_at:
            return 0.0
        return max((now if now is not None else time.time()) - self._sent_at[min(self._sent_at)], 0.0)

    def scores(self) -> pd.DataFrame:
        return self.received.frame(ROW_COLUMNS)

    def _serving_received(self) -> Serving:
        return dataclasses.replace(self.s, scores=self.scores())

    def _queue(self) -> pd.DataFrame:
        if self.close is not None:
            return self.close.queue
        return top_k(self.scores(), self.day, self.cut, self.settings.k)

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
            "criteria": [int(c) for c in str(crit).split(";") if c],
            "cluster_id": cluster if isinstance(cluster, str) else None, "review": None,
        }

    def processed(self) -> int:
        return self.received.processed

    def snapshot(self) -> dict:
        closed = self.close is not None
        cut = self.cut
        q = self._queue()
        if closed:
            c, outside, n_clusters = self.close.counts, self.close.rule_outside, self.close.n_clusters
            dropped = sorted(self.seen_queue - set(q["tx_id"]))
        else:
            sc = self.scores()
            c = counts(sc, self.day, cut, self.settings.k)
            outside = rule_outside(sc, self.day, cut, self.settings.k)
            n_clusters, dropped = None, []
        recent = outside.sort_values(["timestamp", "tx_id"], ascending=False, kind="mergesort").head(LIST_LIMIT)
        return {
            "type": "snapshot", "day": self.day, "t": _iso(self.t),
            "processed_until": _iso(min(self.t, self.watermark)), "lag_seconds": self.lag_seconds(),
            "playing": self.playing, "speed": self.speed, "closed": closed,
            "k": self.settings.k, "model_run_id": self.model_run_id, "processed": self.processed(),
            "queue_status": "confirmed" if closed else "provisional",
            "queue_top": [self.row(r, closed) for r in q.head(LIST_LIMIT).itertuples(index=False)],
            "n_rule_hits": c.n_rule_hits, "n_rule_in_queue": c.n_rule_in_queue, "n_rule_outside": c.n_rule_outside,
            "rule_outside_recent": [self.row(r, False) for r in recent.itertuples(index=False)],
            "n_clusters": n_clusters, "dropped": dropped,
        }
