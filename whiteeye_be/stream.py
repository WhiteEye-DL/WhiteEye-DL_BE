"""재생 통로: 보내기(Publisher) → 점수 붙이기(scorer) → 받기(engine.apply).

- transactions: (t_prev, t] 거래를 timestamp · tx_id 순으로 {"kind":"txn"}, 끝에 {"kind":"mark"} 하나
- alerts: 점수 파일에 있는 거래만 {"kind":"alert", …점수 칸}, mark는 그대로
- 메시지마다 "load"(재생을 load할 때마다 새 값)를 넣어 이전 재생의 늦은 메시지를 버린다
- 정답 칸은 서빙 파일에 없으므로 메시지에도 없다
- 추적(tracing.py, 켜져 있을 때만): mark에만 `traceparent` 헤더. 틱 하나 = 추적 하나
  tick.publish(publish_window) → tick.score(run_scorer) → tick.apply · tick.broadcast(run_receiver)
"""
from __future__ import annotations

import inspect
import math
import time
from collections.abc import Awaitable, Callable

import numpy as np
import pandas as pd

from . import tracing
from .bus import Bus
from .contracts import FORBIDDEN_COLUMNS, SERVE_SCORE_COLUMNS, SERVE_TXN_COLUMNS, Serving

SCORER_GROUP = "whiteeye-scorer"


def txn_topic(run_id: str) -> str:
    return f"{run_id}.transactions"


def alerts_topic(run_id: str) -> str:
    return f"{run_id}.alerts"


def _plain(v):
    if isinstance(v, pd.Timestamp):
        return v.isoformat()
    if isinstance(v, np.generic):
        v = v.item()
    if isinstance(v, float) and math.isnan(v):
        return None
    return v


def _records(df: pd.DataFrame, cols: list[str]) -> list[dict]:
    return [{c: _plain(v) for c, v in zip(cols, row)} for row in df[cols].itertuples(index=False, name=None)]


class Publisher:
    """하루치 거래를 timestamp · tx_id 순으로 정렬해 두고 (t_prev, t] 창을 잘라 메시지로 만든다."""

    def __init__(self, serving: Serving):
        self._days: dict[str, tuple[np.ndarray, list[dict]]] = {}
        tx = serving.txns.assign(_n=serving.txns["tx_id"].astype("int64"))
        for day, g in tx.groupby("day"):
            g = g.sort_values(["timestamp", "_n"], kind="mergesort")
            self._days[day] = (g["timestamp"].to_numpy(), _records(g, SERVE_TXN_COLUMNS))

    def window(self, load: str, day: str, t_prev: pd.Timestamp, t: pd.Timestamp, seq: int) -> list[dict]:
        ts, rows = self._days.get(day, (np.array([], dtype="datetime64[ns]"), []))
        a = int(np.searchsorted(ts, np.datetime64(t_prev), "right"))
        b = int(np.searchsorted(ts, np.datetime64(t), "right"))
        out = [{"kind": "txn", "load": load, "day": day, **r} for r in rows[a:b]]
        out.append({"kind": "mark", "load": load, "day": day, "t": pd.Timestamp(t).isoformat(), "seq": seq,
                    "n_sent": b - a})
        return out


async def publish_window(bus: Bus, pub: Publisher, run_id: str, load: str, day: str,
                         t_prev: pd.Timestamp, t: pd.Timestamp, seq: int,
                         observe: Callable[[float], None] | None = None) -> int:
    """창 하나를 보낸다. observe(걸린 초)는 tick.publish 스팬 안에서 불린다 — 지표 exemplar가 이 추적을 가리키게."""
    t0 = time.perf_counter()
    msgs = pub.window(load, day, t_prev, t, seq)
    mark, topic = msgs[-1], txn_topic(run_id)
    with tracing.span("tick.publish", day=day, t=mark["t"], seq=seq, n_sent=mark["n_sent"]):
        for m in msgs[:-1]:
            await bus.send(topic, m.get("tx_id"), m)
        await bus.send(topic, None, mark, headers=tracing.inject() or None)
        if observe is not None:
            observe(time.perf_counter() - t0)
    return len(msgs) - 1


def scores_by_id(serving: Serving) -> dict[str, dict]:
    cols = [c for c in SERVE_SCORE_COLUMNS if c not in FORBIDDEN_COLUMNS and c in serving.scores.columns]
    return {r["tx_id"]: r for r in _records(serving.scores, cols)}


def score_messages(msgs: list[dict], scores: dict[str, dict]) -> list[dict]:
    out = []
    for m in msgs:
        if m["kind"] == "mark":
            out.append(m)
        elif m["kind"] == "txn" and m["tx_id"] in scores:
            out.append({"kind": "alert", "load": m["load"], **scores[m["tx_id"]]})
    return out


async def run_scorer(bus: Bus, scores: dict[str, dict], run_id: str, group: str = SCORER_GROUP) -> None:
    """tick.score 스팬은 mark를 받을 때 만든다: 시작 = 이 묶음의 첫 거래를 받은 때, 끝 = mark를 넘긴 때."""
    out_topic = alerts_topic(run_id)
    first_ns, n_in, n_out = None, 0, 0
    async for m in bus.consume(txn_topic(run_id), group):
        headers = m.pop("_headers", None)
        if m.get("kind") == "mark" and tracing.has_parent(headers):
            with tracing.span("tick.score", parent=headers, start_time=first_ns, seq=m.get("seq"),
                              n_in=n_in, n_out=n_out):
                await bus.send(out_topic, None, m, headers=tracing.inject() or None)
        else:
            if m.get("kind") == "txn":
                first_ns = first_ns or time.time_ns()
                n_in += 1
            for o in score_messages([m], scores):
                n_out += o["kind"] == "alert"
                await bus.send(out_topic, o.get("tx_id"), o)
        if m.get("kind") == "mark":
            first_ns, n_in, n_out = None, 0, 0


async def _result(events):
    return await events if inspect.isawaitable(events) else events


async def run_receiver(bus: Bus, handle: Callable[[dict], list[str] | Awaitable[list[str]]], run_id: str,
                       on_mark: Callable[[list[str]], Awaitable[None]] | None = None) -> None:
    """handle: engine.apply 또는 지표까지 다는 api의 handle

    추적 헤더가 달린 mark면 handle을 tick.apply, on_mark를 그 아래 tick.broadcast 스팬 안에서 부른다.
    """
    async for m in bus.consume(alerts_topic(run_id), None):
        headers = m.pop("_headers", None)
        if m.get("kind") == "mark" and tracing.has_parent(headers):
            with tracing.span("tick.apply", parent=headers, seq=m.get("seq")) as applied:
                events = await _result(handle(m))
            if on_mark is not None:
                with tracing.span("tick.broadcast", parent=applied, seq=m.get("seq")):
                    await on_mark(events)
            continue
        events = await _result(handle(m))
        if m.get("kind") == "mark" and on_mark is not None:
            await on_mark(events)


class Received:
    """받은 alert · mark. 같은 tx_id · 같은 seq는 한 번만 센다."""

    def __init__(self):
        self.rows: dict[str, dict] = {}
        self.watermark: pd.Timestamp | None = None
        self.processed = 0
        self.duplicates = 0
        self._seqs: set[int] = set()
        self._frame: pd.DataFrame | None = None

    def apply(self, msg: dict) -> None:
        if msg["kind"] == "alert":
            if msg["tx_id"] in self.rows:
                self.duplicates += 1
                return
            self.rows[msg["tx_id"]] = msg
            self._frame = None
        elif msg["kind"] == "mark":
            if msg["seq"] in self._seqs:
                return
            self._seqs.add(msg["seq"])
            self.processed += int(msg["n_sent"])
            t = pd.Timestamp(msg["t"])
            self.watermark = t if self.watermark is None else max(self.watermark, t)

    def frame(self, columns: list[str]) -> pd.DataFrame:
        if self._frame is None:
            df = pd.DataFrame(list(self.rows.values()), columns=["kind", "load", *columns])
            df = df.drop(columns=["kind", "load"])
            df["timestamp"] = pd.to_datetime(df["timestamp"])
            for c in ("rule_ids", "criteria"):
                if c in df:
                    df[c] = df[c].fillna("")
            self._frame = df
        return self._frame
