"""FastAPI — REST · WebSocket. 경로와 응답 모양은 docs/API.md v2 그대로.

uvicorn whiteeye_be.api:app --port 8000
"""
from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import re
import secrets
import time
from datetime import datetime

import pandas as pd
from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from prometheus_client.openmetrics.exposition import CONTENT_TYPE_LATEST as OPENMETRICS_TYPE
from prometheus_client.openmetrics.exposition import generate_latest as generate_openmetrics
from pydantic import BaseModel, field_validator
from starlette.routing import Match

from . import tracing
from .bus import Bus, KafkaBus
from .case_facts import CaseFactsIndex
from .config import Settings
from .contracts import load_serving
from .metrics import ComplianceCollector, Metrics
from .related import NotVisible, RelatedIndex
from .replay import ReplayEngine, day_end
from .stream import Publisher, alerts_topic, publish_window, run_receiver, run_scorer, scores_by_id, txn_topic
from .reports import Conflict, ReportCreate, RoleClash, ReportEdit, ReportStore, draft_from
from .openapi_docs import annotate
from .research import ResearchResults, load_research, pick
from .review_assist import AssistStore, assist, law_kb_for, make_generator, public_assist
from .reviews import ReviewIn, ReviewStore

NOT_FOUND = "거래를 찾을 수 없거나 아직 볼 수 없는 시각입니다"
REPLAY_PRESENTER_ONLY = "공개 체험 서버에서는 재생을 발표자만 조작해요 — 의견 · 보고서는 내 브라우저에만 저장돼요"
NEED_VISITOR = "공개 체험 서버에서는 방문자 ID(X-WhiteEye-Visitor)가 있어야 저장할 수 있어요"
WRITE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
VISITOR_ID = re.compile(r"[A-Za-z0-9_-]{16,64}")   # 화면이 브라우저마다 만드는 임의 ID(UUID)
ANON_SPACE = "-anon"   # 공개 모드에서 키 · 방문자 ID 없는 조회가 보는 빈 공간(방문자 ID 형식과 안 겹침)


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
        app.state.laws = law_kb_for(settings.review_generator, settings.laws_path)   # 데이터 읽기 전에 먼저 멈춤
        app.state.research = (load_research(settings.research_dir) if settings.research_dir
                              else ResearchResults())                                 # 잘못된 결과 파일도 먼저 멈춤
        serving = load_serving(settings.data_dir)
        index = RelatedIndex(serving.txns)
        app.state.serving = serving
        app.state.index = index
        app.state.case_facts = CaseFactsIndex(serving.txns, serving.scores, settings, related=index,
                                              view_bank=serving.view_bank)
        app.state.engine = ReplayEngine(serving, index, settings)
        app.state.store = ReviewStore(settings.db_path, serving.view_bank)
        app.state.reports = ReportStore(settings.db_path)
        app.state.assists = AssistStore(settings.db_path)
        app.state.generator = make_generator(settings.review_generator, settings.review_store)
        compliance = ComplianceCollector(app.state.store)
        app.state.metrics.registry.register(compliance)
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
            tasks.append(asyncio.create_task(run_receiver(app.state.bus, handle_async, settings.run_id,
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
        app.state.metrics.registry.unregister(compliance)

    app = FastAPI(title="WhiteEye BE", lifespan=lifespan)

    def route_path(scope) -> str:
        """요청에 맞는 경로 틀 (라벨에 tx_id 값이 들어가지 않게)"""
        for route in app.router.routes:
            if route.matches(scope)[0] == Match.FULL:
                return getattr(route, "path", "unmatched")
        return "unmatched"

    def is_admin(request: Request) -> bool:
        sent = request.headers.get("x-whiteeye-admin-token", "")
        return bool(settings.admin_token and sent and secrets.compare_digest(sent, settings.admin_token))

    def sent_visitor(request: Request) -> str | None:
        """헤더의 방문자 ID(형식이 맞을 때만)"""
        sent = request.headers.get("x-whiteeye-visitor", "")
        return sent if VISITOR_ID.fullmatch(sent) else None

    def visitor(request: Request) -> str | None:
        """공개 체험 모드에서 이 요청의 공간. 발표자 · 평소 모드는 None(발표자 공간).

        공개 모드에서 키도 방문자 ID도 없는 요청은 빈 공간(ANON_SPACE) — 발표자 기록이 키 없이 읽히지 않게.
        ANON_SPACE는 방문자 ID 형식(16자 이상)과 겹치지 않고, 쓰기는 guard_writes가 먼저 막는다."""
        if not settings.public_demo or is_admin(request):
            return None
        return sent_visitor(request) or ANON_SPACE

    if settings.public_demo:
        # CORS 미들웨어보다 먼저 추가 = 그 안쪽 — 403에도 CORS 헤더가 붙어 화면이 안내 문구를 읽는다
        @app.middleware("http")
        async def guard_writes(request: Request, call_next):
            path = request.url.path
            if request.method in WRITE_METHODS and path.startswith("/api/") and not is_admin(request):
                refuse = (REPLAY_PRESENTER_ONLY if path.startswith("/api/replay/")
                          else NEED_VISITOR if sent_visitor(request) is None else None)
                if refuse:
                    app.state.metrics.write_refused.labels(route=route_path(request.scope)).inc()
                    return JSONResponse({"detail": refuse}, status_code=403)
            return await call_next(request)

    app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])
    tracing.setup("whiteeye-api")          # WHITEEYE_TRACING=on일 때만 (Task 6i)
    tracing.instrument_fastapi(app)
    m = app.state.metrics = Metrics()

    @app.middleware("http")
    async def http_metrics(request: Request, call_next):
        t0 = time.perf_counter()
        response = await call_next(request)
        route = request.scope.get("route")
        path = getattr(route, "path", "unmatched")   # 경로 틀 — tx_id 값이 라벨에 들어가지 않게
        if path != "/metrics":
            m.http.labels(route=path, method=request.method, status=str(response.status_code)).observe(
                time.perf_counter() - t0)
        return response

    @app.get("/metrics")
    def metrics_endpoint(request: Request):
        # Prometheus가 OpenMetrics를 달라고 하면 그 형식으로 — 틱 시간 exemplar(trace_id)는 이 형식에만 실린다
        if "application/openmetrics-text" in request.headers.get("accept", ""):
            return Response(generate_openmetrics(m.registry), media_type=OPENMETRICS_TYPE)
        return Response(generate_latest(m.registry), media_type=CONTENT_TYPE_LATEST)

    async def handle_async(msg: dict) -> list[str]:
        """alerts에서 받은 메시지 하나 반영 + 지표

        마감 계산은 몇 초 걸려 다른 스레드에서 돌린다 — 그동안에도 API · 화면이 답한다.
        """
        e = engine()
        t0 = time.perf_counter()
        due = receive(msg)
        load_id = e.load_id
        events = e.finish_close(load_id, await asyncio.to_thread(e.close_job())) if due else []
        return applied(msg, events, time.perf_counter() - t0)

    def handle(msg: dict) -> list[str]:
        """handle_async와 같은 일을 한 번에 (테스트용)"""
        e = engine()
        t0 = time.perf_counter()
        events = e.finish_close(e.load_id, e.close_job()()) if receive(msg) else []
        return applied(msg, events, time.perf_counter() - t0)

    def receive(msg: dict) -> bool:
        e = engine()
        current = msg.get("load") == e.load_id
        if current and msg.get("kind") == "alert":
            m.received.inc()
            if msg["tx_id"] in e.received.rows:
                m.duplicate.inc()
        return e.receive(msg)

    def applied(msg: dict, events: list[str], seconds: float) -> list[str]:
        e = engine()
        if msg.get("load") == e.load_id and msg.get("kind") == "mark":
            m.tick.labels(stage="apply").observe(seconds, tracing.exemplar())
            m.lag.set(e.lag_seconds())
        if "closed" in events:
            cq = app.state.serving.close_queue
            want = set(cq.loc[cq["day"] == e.day, "tx_id"])
            m.close_mismatch.labels(day=e.day).set(len(want ^ set(e.close.queue["tx_id"])))
            alerts = [(tx_id, [hit["rule_id"] for hit in e._reasons.get(tx_id, [])], in_queue)
                      for frame, in_queue in ((e.close.queue, True), (e.close.rule_outside, False))
                      for tx_id in frame["tx_id"]]
            app.state.store.capture_day(e.day, alerts)
        return events

    app.state.handle = handle

    def observe_lag() -> None:
        """틱마다 한 번 — 신선도 SLO의 SLI. 재생 중이거나 마감 mark를 기다리는 동안만"""
        e = engine()
        if e.playing or (e.close is None and e.t >= e.midnight):
            lag = e.lag_seconds()
            m.lag.set(lag)
            m.lag_hist.observe(lag)

    app.state.observe_lag = observe_lag

    def drop_future(rows: list[dict], cut, route: str) -> list[dict]:
        """응답 직전 마지막 확인 — 보이는 시각 뒤 행은 세고 뺀다 (통과 조건 ②를 운영 중에도).

        cut 계산이 틀려도 0으로 나오지 않게, 불러온 날의 다음 날 0시부터는 cut과 따로 본다.
        """
        next_day = pd.Timestamp(engine().day) + pd.Timedelta(days=1)
        ok = [r for r in rows if (ts := pd.Timestamp(r["timestamp"])) <= cut and ts < next_day]
        if len(ok) != len(rows):
            m.future_leak.labels(route=route, day=engine().day).inc(len(rows) - len(ok))
        return ok

    # ---- 공통 ----
    def engine() -> ReplayEngine:
        return app.state.engine

    def with_reviews(rows: list[dict], day: str, who: str | None = None) -> list[dict]:
        latest = app.state.store.latest(day, who)
        for r in rows:
            rv = latest.get(r["tx_id"])
            r["review"] = {"opinion": rv["opinion"], "created_at": rv["created_at"]} if rv else None
        return rows

    def snapshot(who: str | None = None) -> dict:
        """요청의 저장 공간에 맞춰 검토 표시를 붙인 재생 상태."""
        e = engine()
        s = e.snapshot()
        cut = e.cut
        s["queue_top"] = drop_future(s["queue_top"], cut, "snapshot")
        s["rule_outside_recent"] = drop_future(s["rule_outside_recent"], cut, "snapshot")
        with_reviews(s["queue_top"], e.day, who)
        with_reviews(s["rule_outside_recent"], e.day, who)
        return s

    def broadcast_snapshot() -> dict:
        # 공개 방송은 누구나 받을 수 있으므로 개인별 검토 표시는 인증된 REST 조회에서 읽는다.
        return snapshot(ANON_SPACE if settings.public_demo else None)

    async def publish_pending() -> None:
        e = engine()
        while (w := e.take_window()) is not None:
            m.published.inc(await publish_window(
                app.state.bus, app.state.publisher, settings.run_id, *w,
                observe=lambda secs: m.tick.labels(stage="publish").observe(secs, tracing.exemplar())))
        m.replay_t.set(e.t.timestamp())

    async def broadcast() -> None:
        if not app.state.clients:
            return
        t0 = time.perf_counter()
        msg = broadcast_snapshot()
        for ws in list(app.state.clients):
            try:
                await ws.send_json(msg)
            except Exception:
                app.state.clients.discard(ws)
        m.tick.labels(stage="broadcast").observe(time.perf_counter() - t0, tracing.exemplar())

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

    def cut_of(tx_id: str) -> pd.Timestamp:
        """이 거래에서 볼 수 있는 시각. 다음 날을 불러와도 지난 날 거래는 그날 마감 때 본 데까지만 본다."""
        e, rows = engine(), app.state.txns_by_tx
        return min(e.cut, day_end(str(rows.loc[tx_id, "day"]))) if tx_id in rows.index else e.cut

    def in_queue(tx_id: str, day: str) -> bool:
        """그날 목록 안인지. 불러온 날은 재생 중 목록, 지난 날은 빌드 때 정한 마감 목록(서버 마감과 같은 계산)."""
        e = engine()
        if day == e.day:
            return tx_id in set(e._queue()["tx_id"])
        cq = app.state.serving.close_queue
        return bool(((cq["day"] == day) & (cq["tx_id"] == tx_id)).any())

    def related_of(tx_id: str, m: int | None = None):
        s = settings if m is None else dataclasses.replace(settings, related_limit=m)
        try:
            return app.state.index.related(tx_id, cut_of(tx_id), s)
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
        m.watch_day(engine().day)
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
    def state(who: str | None = Depends(visitor)):
        return snapshot(who)

    @app.get("/api/days/{day}/queue")
    def queue(day: str, who: str | None = Depends(visitor)):
        e = require_closed(day)
        rows = [e.row(r, True) for r in e.close.queue.itertuples(index=False)]
        return {**list_meta(e), "items": with_reviews(rows, day, who)}

    @app.get("/api/days/{day}/rule-outside")
    def outside(day: str, who: str | None = Depends(visitor)):
        e = require_closed(day)
        rows = [e.row(r, False) for r in e.close.rule_outside.itertuples(index=False)]
        return {**list_meta(e), "items": with_reviews(rows, day, who)}

    @app.get("/api/transactions/{tx_id}/related")
    def related(tx_id: str, m: int = Query(10, ge=1, le=30), who: str | None = Depends(visitor)):
        rel = related_of(tx_id, m)
        e, cut = engine(), cut_of(tx_id)
        day = str(app.state.txns_by_tx.loc[tx_id, "day"])
        rank, cluster = None, None
        if day == e.day:
            q = e._queue()
            hit = q.index[q["tx_id"] == tx_id]
            if len(hit):
                rank = int(q.loc[hit[0], "rank"])
            if e.close is not None:
                cluster = dict(zip(e.close.queue["tx_id"], e.close.queue["cluster_id"])).get(tx_id)
        else:  # 지난 날 거래는 빌드 때 정한 그날 마감 목록의 순위 · 묶음(#40 리뷰)
            cq = app.state.serving.close_queue
            hit = cq[(cq["day"] == day) & (cq["tx_id"] == tx_id)]
            if len(hit):
                rank = int(hit.iloc[0]["rank"])
                cluster = hit.iloc[0]["cluster_id"]
        anchor = with_reviews([any_row(tx_id, rank)], day, who)[0]
        if cluster is not None and not pd.isna(cluster):
            anchor["cluster_id"] = cluster
        return {
            "anchor": anchor,
            "related": [{"row": row, "rank": i.rank, "relation": i.relation, "method": i.method}
                        for i, row in ((i, any_row(i.tx_id, None)) for i in rel.items)
                        if drop_future([row], cut, "related")],
            "n_more": rel.n_more,
            "visible_until": cut.isoformat(),
        }

    def facts_at_cut(tx_id: str) -> dict:
        cut = cut_of(tx_id)
        try:
            facts = app.state.case_facts.build(tx_id, cut)
        except (KeyError, NotVisible):
            raise HTTPException(404, NOT_FOUND)
        facts["related"] = [r for r in facts["related"]
                            if drop_future([r["tx"]], cut, "case_facts")]
        return facts

    @app.get("/api/transactions/{tx_id}/case-facts")
    def case_facts(tx_id: str):
        return facts_at_cut(tx_id)

    # ---- RAG 심사 의견 생성 · 검증 (공통 연동 명세 §3 · §5) ----
    @app.post("/api/transactions/{tx_id}/review-assist")
    def make_review_assist(tx_id: str, who: str | None = Depends(visitor)):
        facts = facts_at_cut(tx_id)
        out = assist(facts, app.state.generator, laws=app.state.laws)
        if out["status"] == "failed" and out.get("reason") == "생성 결과 없음":
            if app.state.generator.mode == "stored":
                raise HTTPException(503, "이 거래에 준비된 분석 의견 저장본이 없어요. 담당자 판단을 저장하고 보고서를 작성할 수 있어요.")
            raise HTTPException(503, f"심사 의견을 만들 수 없습니다(생성 방식: {app.state.generator.mode})")
        app.state.assists.add(tx_id, out, facts["view_bank"], who)
        return public_assist(out)

    @app.get("/api/transactions/{tx_id}/review-assist")
    def get_review_assist(tx_id: str, who: str | None = Depends(visitor)):
        out = app.state.assists.latest(tx_id, app.state.serving.view_bank, who)
        if out is None:
            raise HTTPException(404, "이 거래의 심사 의견이 없습니다")
        return public_assist(out)

    # ---- 모의 보고서 (공통 연동 명세 §4) ----
    @app.post("/api/reports", status_code=201)
    def create_report(body: ReportCreate, who: str | None = Depends(visitor)):
        facts = facts_at_cut(body.tx_id)
        history = app.state.store.history(body.tx_id, who)
        if not history:
            raise HTTPException(409, "담당자 의견을 먼저 저장해 주세요")
        latest_assist = app.state.assists.latest(body.tx_id, facts["view_bank"], who)
        draft = draft_from(facts, history[-1], datetime.now().isoformat(timespec="seconds"),
                           assist=public_assist(latest_assist) if latest_assist is not None else None, visitor=who)
        try:
            return app.state.reports.create(draft, facts["view_bank"], who)
        except Conflict as err:
            raise HTTPException(409, str(err))

    @app.put("/api/reports/{report_id}")
    def edit_report(report_id: str, body: ReportEdit, who: str | None = Depends(visitor)):
        try:
            out = app.state.reports.edit(report_id, body, app.state.serving.view_bank, who)
        except Conflict as err:
            raise HTTPException(409, str(err))
        except RoleClash as err:
            raise HTTPException(422, str(err))
        if out is None:
            raise HTTPException(404, "보고서를 찾을 수 없습니다")
        return out

    @app.get("/api/reports/{report_id}/versions")
    def report_versions(report_id: str, who: str | None = Depends(visitor)):
        out = app.state.reports.versions(report_id, app.state.serving.view_bank, who)
        if not out:
            raise HTTPException(404, "보고서를 찾을 수 없습니다")
        return out

    @app.get("/api/transactions/{tx_id}/report")
    def report_of(tx_id: str, who: str | None = Depends(visitor)):
        out = app.state.reports.latest_for_tx(tx_id, app.state.serving.view_bank, who)
        if out is None:
            raise HTTPException(404, "이 거래의 보고서가 없습니다")
        return out

    @app.post("/api/reviews", status_code=201)
    def add_review(body: ReviewIn, who: str | None = Depends(visitor)):
        e = engine()
        rel = related_of(body.tx_id)
        day = str(app.state.txns_by_tx.loc[body.tx_id, "day"])
        seen = e.first_seen.get(body.tx_id)
        rules = [hit["rule_id"] for hit in e._reasons.get(body.tx_id, [])]
        return app.state.store.add(body, day, [i.tx_id for i in rel.items], cut_of(body.tx_id).isoformat(),
                                   seen.isoformat(timespec="seconds") if seen else None,
                                   rule_ids=rules, in_queue=in_queue(body.tx_id, day), visitor=who)

    @app.get("/api/reviews")
    def list_reviews(day: str | None = None, who: str | None = Depends(visitor)):
        return app.state.store.list(day, who)

    @app.get("/api/reviews/{tx_id}/history")
    def history(tx_id: str, who: str | None = Depends(visitor)):
        return app.state.store.history(tx_id, who)

    @app.get("/api/models")
    def models():
        return app.state.serving.model_cards

    # ---- 연구 결과 (읽기 전용, INTERFACE §7-3) ----
    @app.get("/api/research/runs")
    def research_runs(bank_id: str | None = None, scenario: str | None = None, model_id: str | None = None,
                      status: str | None = None):
        return pick(app.state.research.runs, bank_id=bank_id, scenario=scenario, model_id=model_id,
                    status=status)

    @app.get("/api/research/metrics")
    def research_metrics(bank_id: str | None = None, scenario: str | None = None,
                         model_id: str | None = None, day: str | None = None, k: int | None = None,
                         run_id: str | None = None, status: str | None = None):
        return pick(app.state.research.metrics, bank_id=bank_id, scenario=scenario, model_id=model_id,
                    day=day, k=k, run_id=run_id, status=status)

    @app.get("/api/research/case-comparison")
    def research_case_comparison(tx_id: int | None = None, day: str | None = None,
                                 bank_id: str | None = None, scenario: str | None = None,
                                 model_id: str | None = None, run_id: str | None = None,
                                 status: str | None = None):
        return pick(app.state.research.case_comparison, tx_id=tx_id, day=day, bank_id=bank_id,
                    scenario=scenario, model_id=model_id, run_id=run_id, status=status)

    # ---- WebSocket ----
    @app.websocket("/ws/replay")
    async def ws_replay(ws: WebSocket):
        await ws.accept()
        await ws.send_json(broadcast_snapshot())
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
            observe_lag()                  # 이번 틱을 보내기 전, 지난 틱들이 얼마나 밀렸나
            if e.playing:
                e.step(settings.tick_seconds)
                await publish_pending()   # 화면 갱신은 mark를 받았을 때(run_receiver → broadcast)

    app.state.broadcast = broadcast
    annotate(app)   # Swagger(/docs) 분류 · 요약 · 응답 예시
    return app


app = create_app(Settings.from_env())
