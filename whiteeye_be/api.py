"""FastAPI — REST · WebSocket. 경로와 응답 모양은 docs/API.md v2 그대로.

uvicorn whiteeye_be.api:app --port 8000
"""
from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import re

import pandas as pd
from fastapi import FastAPI, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, field_validator

from .bus import Bus, KafkaBus
from .config import Settings
from .contracts import load_serving
from .related import NotVisible, RelatedIndex
from .replay import ReplayEngine
from .stream import Publisher, alerts_topic, publish_window, run_receiver, run_scorer, scores_by_id, txn_topic
from .reviews import ReviewIn, ReviewStore

NOT_FOUND = "거래를 찾을 수 없거나 아직 볼 수 없는 시각입니다"


class LoadIn(BaseModel):
    day: str
    start: str | None = None

    @field_validator("start")
    @classmethod
    def hhmm(cls, v):
        if v is not None and not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", v):
            raise ValueError("start는 HH:MM")
        return v


class SpeedIn(BaseModel):
    minutes_per_sec: int


def create_app(settings: Settings, bus: Bus | None = None, start_ticker: bool = True,
               start_consumers: bool = True) -> FastAPI:
    """bus가 없으면 KafkaBus(settings.kafka). 테스트는 MemoryBus를 넣고 소비자 · 틱을 끈 뒤 직접 비운다."""
    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI):
        serving = load_serving(settings.data_dir)
        index = RelatedIndex(serving.txns)
        app.state.serving = serving
        app.state.index = index
        app.state.engine = ReplayEngine(serving, index, settings)
        app.state.store = ReviewStore(settings.db_path)
        app.state.clients = set()
        app.state.scores_by_tx = serving.scores.set_index("tx_id")
        app.state.txns_by_tx = serving.txns.set_index("tx_id")
        app.state.publisher = Publisher(serving)
        app.state.bus = bus or KafkaBus(settings.kafka, [txn_topic(settings.run_id), alerts_topic(settings.run_id)])
        await app.state.bus.start()
        tasks = []
        if start_consumers:
            if settings.scorer_in_app:  # 로컬 개발용. compose에서는 scorer가 별도 컨테이너
                tasks.append(asyncio.create_task(run_scorer(app.state.bus, scores_by_id(serving), settings.run_id)))
            tasks.append(asyncio.create_task(run_receiver(app.state.bus, app.state.engine, settings.run_id,
                                                          on_mark=lambda events: broadcast())))
            await asyncio.sleep(0.5)  # 받는 쪽이 끝 위치를 잡은 뒤 첫 창을 보냄
        await publish_pending()
        if start_ticker:
            tasks.append(asyncio.create_task(_ticker(app)))
        yield
        for task in tasks:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        await app.state.bus.stop()

    app = FastAPI(title="WhiteEye BE", lifespan=lifespan)
    app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])

    # ---- 공통 ----
    def engine() -> ReplayEngine:
        return app.state.engine

    def with_reviews(rows: list[dict], day: str) -> list[dict]:
        latest = app.state.store.latest(day)
        for r in rows:
            rv = latest.get(r["tx_id"])
            r["review"] = {"opinion": rv["opinion"], "created_at": rv["created_at"]} if rv else None
        return rows

    def snapshot() -> dict:
        e = engine()
        s = e.snapshot()
        with_reviews(s["queue_top"], e.day)
        with_reviews(s["rule_outside_recent"], e.day)
        return s

    async def publish_pending() -> None:
        e = engine()
        while (w := e.take_window()) is not None:
            await publish_window(app.state.bus, app.state.publisher, settings.run_id, *w)

    async def broadcast() -> None:
        if not app.state.clients:
            return
        msg = snapshot()
        for ws in list(app.state.clients):
            try:
                await ws.send_json(msg)
            except Exception:
                app.state.clients.discard(ws)

    def any_row(tx_id: str, rank: int | None) -> dict:
        t = app.state.txns_by_tx.loc[tx_id]
        sc = app.state.scores_by_tx.loc[tx_id] if tx_id in app.state.scores_by_tx.index else None
        crit = "" if sc is None else (sc["criteria"] or "")
        return {
            "tx_id": tx_id, "timestamp": pd.Timestamp(t["timestamp"]).isoformat(),
            "sender": t["sender"], "receiver": t["receiver"], "amount_usd": float(t["amount_usd"]),
            "payment_format": t["payment_format"], "score": None if sc is None else float(sc["score"]),
            "rank": rank, "rule_hits": engine()._reasons.get(tx_id, []),
            "criteria": [int(c) for c in crit.split(";") if c], "cluster_id": None, "review": None,
        }

    def related_of(tx_id: str, m: int | None = None):
        e = engine()
        s = settings if m is None else dataclasses.replace(settings, related_limit=m)
        try:
            return app.state.index.related(tx_id, e.cut, s)
        except (KeyError, NotVisible):
            raise HTTPException(404, NOT_FOUND)

    def require_closed(day: str):
        e = engine()
        if e.day != day or e.close is None:
            raise HTTPException(409, "아직 마감 전입니다")
        return e

    def list_meta(e: ReplayEngine) -> dict:
        c = e.close.counts
        return {"day": e.day, "k": settings.k, "model_run_id": e.model_run_id,
                "n_rule_hits": c.n_rule_hits, "n_rule_in_queue": c.n_rule_in_queue,
                "n_rule_outside": c.n_rule_outside, "n_clusters": e.close.n_clusters}

    # ---- REST ----
    @app.get("/api/days")
    def days():
        return engine().days

    @app.post("/api/replay/load")
    async def load(body: LoadIn):
        try:
            engine().load(body.day, body.start)
        except KeyError:
            raise HTTPException(404, "재생할 수 없는 날짜입니다")
        await publish_pending()
        await broadcast()
        return snapshot()

    @app.post("/api/replay/play")
    async def play():
        engine().play()
        await broadcast()
        return snapshot()

    @app.post("/api/replay/pause")
    async def pause():
        engine().pause()
        await broadcast()
        return snapshot()

    @app.post("/api/replay/speed")
    async def speed(body: SpeedIn):
        try:
            engine().set_speed(body.minutes_per_sec)
        except ValueError:
            raise HTTPException(422, "속도는 1 · 10 · 60 중 하나")
        await broadcast()
        return snapshot()

    @app.get("/api/replay/state")
    def state():
        return snapshot()

    @app.get("/api/days/{day}/queue")
    def queue(day: str):
        e = require_closed(day)
        rows = [e.row(r, True) for r in e.close.queue.itertuples(index=False)]
        return {**list_meta(e), "items": with_reviews(rows, day)}

    @app.get("/api/days/{day}/rule-outside")
    def outside(day: str):
        e = require_closed(day)
        rows = [e.row(r, False) for r in e.close.rule_outside.itertuples(index=False)]
        return {**list_meta(e), "items": with_reviews(rows, day)}

    @app.get("/api/transactions/{tx_id}/related")
    def related(tx_id: str, m: int = Query(10, ge=1, le=30)):
        rel = related_of(tx_id, m)
        e = engine()
        rank = None
        q = e._queue()
        hit = q.index[q["tx_id"] == tx_id]
        if len(hit):
            rank = int(q.loc[hit[0], "rank"])
        anchor = with_reviews([any_row(tx_id, rank)], e.day)[0]
        if e.close is not None:
            cl = dict(zip(e.close.queue["tx_id"], e.close.queue["cluster_id"]))
            anchor["cluster_id"] = cl.get(tx_id)
        return {
            "anchor": anchor,
            "related": [{"row": any_row(i.tx_id, None), "rank": i.rank, "relation": i.relation, "method": i.method}
                        for i in rel.items],
            "n_more": rel.n_more,
            "visible_until": e.cut.isoformat(),
        }

    @app.post("/api/reviews", status_code=201)
    def add_review(body: ReviewIn):
        e = engine()
        rel = related_of(body.tx_id)
        day = str(app.state.txns_by_tx.loc[body.tx_id, "day"])
        seen = e.first_seen.get(body.tx_id)
        return app.state.store.add(body, day, [i.tx_id for i in rel.items], e.cut.isoformat(),
                                   seen.isoformat(timespec="seconds") if seen else None)

    @app.get("/api/reviews")
    def list_reviews(day: str | None = None):
        return app.state.store.list(day)

    @app.get("/api/reviews/{tx_id}/history")
    def history(tx_id: str):
        return app.state.store.history(tx_id)

    @app.get("/api/models")
    def models():
        return app.state.serving.model_cards

    # ---- WebSocket ----
    @app.websocket("/ws/replay")
    async def ws_replay(ws: WebSocket):
        await ws.accept()
        await ws.send_json(snapshot())
        app.state.clients.add(ws)
        try:
            while True:
                await ws.receive_text()  # 화면에서 오는 메시지는 없다. 끊김만 감지
        except WebSocketDisconnect:
            pass
        finally:
            app.state.clients.discard(ws)

    async def _ticker(app_: FastAPI) -> None:
        while True:
            await asyncio.sleep(settings.tick_seconds)
            e = engine()
            if e.playing:
                e.step(settings.tick_seconds)
                await publish_pending()   # 화면 갱신은 mark를 받았을 때(run_receiver → broadcast)

    app.state.broadcast = broadcast
    return app


app = create_app(Settings.from_env())
