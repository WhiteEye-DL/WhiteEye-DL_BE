"""공개 체험 모드 (WHITEEYE_PUBLIC_DEMO=1) — 청중이 직접 눌러 보되 발표 상태는 꼬이지 않게.

- 재생 조작(불러오기 · 재생 · 멈춤 · 속도)은 발표자(X-WhiteEye-Admin-Token)만
- 의견 · 보고서는 방문자(X-WhiteEye-Visitor, 브라우저마다 하나)마다 따로 저장 · 조회 — 남과 발표자에게 안 보임
- 마감 기록 · 준법감시 지표는 발표자 공간만 센다
Tailscale Funnel로 들어온 요청은 로컬 요청과 구별할 헤더가 없어서, 발표자는 IP가 아니라 토큰으로 가린다.
"""
import pytest
from fastapi.testclient import TestClient

from whiteeye_be.api import create_app
from whiteeye_be.bus import MemoryBus
from whiteeye_be.config import Settings

from .conftest import K
from .pipeline import Pump

DAY = "2022-09-09"
ADMIN = {"X-WhiteEye-Admin-Token": "s3cret"}
ANN = {"X-WhiteEye-Visitor": "0f8c2a5e-1111-4a2b-9c3d-aaaaaaaaaaaa"}
BOB = {"X-WhiteEye-Visitor": "7d1e9b40-2222-4c5d-8e6f-bbbbbbbbbbbb"}

REPLAY = [
    ("/api/replay/load", {"day": DAY}),
    ("/api/replay/play", None),
    ("/api/replay/pause", None),
    ("/api/replay/speed", {"minutes_per_sec": 60}),
]


def _client(serve_dir, tmp_path, **kw):
    s = Settings(k=K, data_dir=serve_dir, db_path=tmp_path / "reviews.sqlite", **kw)
    return TestClient(create_app(s, bus=MemoryBus(), start_ticker=False, start_consumers=False))


@pytest.fixture
def pub(serve_dir, tmp_path):
    with _client(serve_dir, tmp_path, public_demo=True, admin_token="s3cret") as c:
        yield c


def close_day(c):
    """발표자가 그날을 마감까지 재생한다"""
    st = c.app.state
    pump = Pump(st.engine, st.serving, st.bus, run_id="whiteeye", apply=st.handle)
    assert c.post("/api/replay/load", json={"day": DAY}, headers=ADMIN).status_code == 200
    pump.flush()
    c.post("/api/replay/speed", json={"minutes_per_sec": 60}, headers=ADMIN)
    c.post("/api/replay/play", headers=ADMIN)
    st.engine.step(10_000)
    assert pump.flush() == ["closed"]
    return c.get(f"/api/days/{DAY}/queue", headers=ANN).json()["items"][0]["tx_id"]


def review(c, tx, who, reason="사유"):
    return c.post("/api/reviews", json={"tx_id": tx, "opinion": "investigate", "reason": reason}, headers=who)


# ---- 재생은 발표자만 ----

@pytest.mark.parametrize("path,body", REPLAY, ids=[p for p, _ in REPLAY])
def test_audience_cannot_touch_replay(pub, path, body):
    for headers in ({}, ANN, {"X-WhiteEye-Admin-Token": "wrong"}, {"X-WhiteEye-Admin-Token": ""}):
        r = pub.post(path, json=body, headers=headers) if body else pub.post(path, headers=headers)
        assert r.status_code == 403
        assert "발표자만" in r.json()["detail"]


def test_refused_replay_changes_nothing(pub):
    def state():
        out = pub.get("/api/replay/state").json()
        out.pop("lag_seconds")   # 실제 시간에 따라 바뀌는 값
        return out

    before = state()
    pub.post("/api/replay/load", json={"day": DAY}, headers=ANN)
    pub.post("/api/replay/play", headers=ANN)
    assert state() == before


def test_presenter_controls_replay(pub):
    assert pub.post("/api/replay/load", json={"day": DAY}, headers=ADMIN).status_code == 200
    assert pub.get("/api/replay/state").json()["day"] == DAY


# ---- 의견 · 보고서는 방문자마다 ----

def test_visitor_can_save_and_only_they_see_it(pub):
    tx = close_day(pub)
    assert review(pub, tx, ANN, "앤의 사유").status_code == 201
    assert [r["reason"] for r in pub.get("/api/reviews", params={"day": DAY}, headers=ANN).json()] == ["앤의 사유"]
    assert pub.get("/api/reviews", params={"day": DAY}, headers=BOB).json() == []
    assert pub.get("/api/reviews", params={"day": DAY}, headers=ADMIN).json() == []      # 발표자 공간
    assert pub.get("/api/reviews", params={"day": DAY}, headers=ADMIN).json() == []
    assert len(pub.get(f"/api/reviews/{tx}/history", headers=ANN).json()) == 1
    assert pub.get(f"/api/reviews/{tx}/history", headers=BOB).json() == []


def test_queue_review_marks_are_per_visitor(pub):
    tx = close_day(pub)
    review(pub, tx, ANN)
    mark = lambda h: next(i for i in pub.get(f"/api/days/{DAY}/queue", headers=h).json()["items"]
                          if i["tx_id"] == tx)["review"]
    assert mark(ANN)["opinion"] == "investigate"
    assert mark(BOB) is None
    assert mark({}) is None
    assert pub.get(f"/api/transactions/{tx}/related", headers=BOB).json()["anchor"]["review"] is None


def test_write_without_visitor_is_refused(pub):
    tx = close_day(pub)
    for headers in ({}, {"X-WhiteEye-Visitor": "short"}, {"X-WhiteEye-Visitor": "a" * 65}):
        r = review(pub, tx, headers)
        assert r.status_code == 403
        assert "방문자 ID" in r.json()["detail"]


def test_presenter_writes_to_main_space(pub):
    tx = close_day(pub)
    assert review(pub, tx, {**ADMIN, **ANN}, "발표자 사유").status_code == 201   # 토큰이 있으면 발표자 공간
    assert [r["reason"] for r in pub.get("/api/reviews", params={"day": DAY}, headers=ADMIN).json()] == ["발표자 사유"]
    assert pub.get("/api/reviews", params={"day": DAY}, headers=ANN).json() == []


def test_reports_are_per_visitor(pub):
    tx = close_day(pub)
    review(pub, tx, ANN)
    review(pub, tx, BOB)
    ann = pub.post("/api/reports", json={"tx_id": tx}, headers=ANN)
    bob = pub.post("/api/reports", json={"tx_id": tx}, headers=BOB)
    assert ann.status_code == bob.status_code == 201                  # 같은 거래라도 각자 하나씩
    rid = ann.json()["report_id"]
    assert rid != bob.json()["report_id"]
    assert ANN["X-WhiteEye-Visitor"] not in rid                       # 방문자 ID 자체는 드러나지 않음
    assert pub.get(f"/api/reports/{rid}/versions", headers=BOB).status_code == 404
    assert pub.get(f"/api/reports/{rid}/versions", headers=ADMIN).status_code == 404
    edit = {"base_version": 1, "author": "앤", "notes": "메모", "edit_reason": "메모 추가", "status": "revised"}
    assert pub.put(f"/api/reports/{rid}", json=edit, headers=BOB).status_code == 404   # 남의 보고서는 못 고침
    assert pub.put(f"/api/reports/{rid}", json=edit, headers=ANN).status_code == 200
    assert pub.get(f"/api/transactions/{tx}/report", headers=ANN).json()["version"] == 2
    assert pub.get(f"/api/transactions/{tx}/report", headers=BOB).json()["version"] == 1


def test_report_needs_own_opinion(pub):
    tx = close_day(pub)
    review(pub, tx, ANN)
    assert pub.post("/api/reports", json={"tx_id": tx}, headers=BOB).status_code == 409


def test_visitor_can_make_review_assist(pub):
    tx = close_day(pub)
    assert pub.post(f"/api/transactions/{tx}/review-assist", headers=ANN).status_code == 200
    assert pub.get(f"/api/transactions/{tx}/review-assist", headers=ANN).status_code == 200


def test_review_assist_is_per_visitor(pub):
    """청중이 분석 의견을 열어도 발표자 · 다른 청중의 분석 의견과 보고서 초안은 그대로(BE #44 리뷰)"""
    tx = close_day(pub)
    assert pub.post(f"/api/transactions/{tx}/review-assist", headers=ANN).status_code == 200
    assert pub.get(f"/api/transactions/{tx}/review-assist", headers=ADMIN).status_code == 404  # 발표자
    assert pub.get(f"/api/transactions/{tx}/review-assist", headers=BOB).status_code == 404  # 다른 청중
    assert review(pub, tx, ADMIN, "발표자 사유").status_code == 201
    rep = pub.post("/api/reports", json={"tx_id": tx}, headers=ADMIN)
    assert rep.status_code == 201
    assert rep.json()["sections"]["5_suspicion_basis"]["ai_generator"] is None                                       # 청중 분석 의견이 안 들어감
    review(pub, tx, ANN)
    mine = pub.post("/api/reports", json={"tx_id": tx}, headers=ANN)
    assert mine.json()["sections"]["5_suspicion_basis"]["ai_generator"] is not None                                  # 청중 자기 보고서에는 들어감


def test_presenter_review_assist_goes_to_main_space(pub):
    tx = close_day(pub)
    assert pub.post(f"/api/transactions/{tx}/review-assist", headers={**ADMIN, **ANN}).status_code == 200
    assert pub.get(f"/api/transactions/{tx}/review-assist", headers=ADMIN).status_code == 200
    assert pub.get(f"/api/transactions/{tx}/review-assist", headers=ANN).status_code == 404


def test_reads_without_key_or_visitor_see_nothing(pub):
    """공개 모드에서 키도 방문자 ID도 없는 조회는 빈 공간 — 발표자 의견 · 분석 의견 · 보고서가 안 읽힘(코덱스 검토)"""
    tx = close_day(pub)
    assert review(pub, tx, ADMIN, "발표자 사유").status_code == 201
    assert pub.post(f"/api/transactions/{tx}/review-assist", headers=ADMIN).status_code == 200
    rid = pub.post("/api/reports", json={"tx_id": tx}, headers=ADMIN).json()["report_id"]
    assert pub.get("/api/reviews", params={"day": DAY}).json() == []
    assert pub.get(f"/api/reviews/{tx}/history").json() == []
    assert pub.get(f"/api/transactions/{tx}/review-assist").status_code == 404
    assert pub.get(f"/api/reports/{rid}/versions").status_code == 404
    assert pub.get(f"/api/transactions/{tx}/report").status_code == 404
    assert all(r.get("review") is None for r in pub.get(f"/api/days/{DAY}/queue").json()["items"])
    bad = {"X-WhiteEye-Visitor": "short"}                                  # 형식이 틀린 ID도 같음
    assert pub.get("/api/reviews", params={"day": DAY}, headers=bad).json() == []
    assert review(pub, tx, {}).status_code == 403                          # 쓰기는 그대로 막힘
    assert [r["reason"] for r in pub.get("/api/reviews", params={"day": DAY}, headers=ADMIN).json()] == ["발표자 사유"]


def test_compliance_counts_presenter_space_only(pub):
    tx = close_day(pub)
    review(pub, tx, ANN)
    _days, _alerts, reviews = pub.app.state.store.compliance_snapshot()
    assert reviews == []


def test_public_broadcast_keeps_presenter_reviews_in_their_rest_space(pub):
    tx = close_day(pub)
    assert review(pub, tx, ADMIN).status_code == 201
    presenter = pub.get("/api/replay/state", headers=ADMIN).json()
    assert any(row["tx_id"] == tx and row["review"] for row in presenter["queue_top"])

    def has_no_reviews(snapshot):
        assert any(row["tx_id"] == tx for row in snapshot["queue_top"])
        assert all(row["review"] is None for row in snapshot["queue_top"] + snapshot["rule_outside_recent"])

    with pub.websocket_connect("/ws/replay") as ws:
        has_no_reviews(ws.receive_json())
        assert pub.post("/api/replay/speed", json={"minutes_per_sec": 1}, headers=ADMIN).status_code == 200
        update = ws.receive_json()
        assert update["speed"] == 1
        has_no_reviews(update)

# ---- 읽기 · 방송 · 지표 ----

def test_reads_and_broadcast_still_work(pub):
    assert pub.get("/api/days").status_code == 200
    assert pub.get("/metrics").status_code == 200
    with pub.websocket_connect("/ws/replay") as ws:
        assert ws.receive_json()["type"] == "snapshot"


def test_cors_preflight_and_refusal_header(pub):
    r = pub.options("/api/reviews", headers={"Origin": "https://example.com", "Access-Control-Request-Method": "POST"})
    assert r.status_code == 200
    r = pub.post("/api/replay/play", headers={"Origin": "https://example.com"})
    assert r.status_code == 403
    assert r.headers.get("access-control-allow-origin") == "*"   # Vercel 화면이 안내 문구를 읽는다


def test_refusals_are_counted(pub):
    pub.post("/api/replay/play")
    text = pub.get("/metrics").text
    assert 'whiteeye_write_refused_total{route="/api/replay/play"} 1.0' in text


# ---- 평소 모드는 그대로 ----

def test_default_mode_ignores_visitor_header(serve_dir, tmp_path):
    with _client(serve_dir, tmp_path) as c:
        assert c.app.state  # noqa
        assert c.post("/api/replay/load", json={"day": DAY}).status_code == 200
        st = c.app.state
        pump = Pump(st.engine, st.serving, st.bus, run_id="whiteeye", apply=st.handle)
        pump.flush()
        c.post("/api/replay/speed", json={"minutes_per_sec": 60})
        c.post("/api/replay/play")
        st.engine.step(10_000)
        assert pump.flush() == ["closed"]
        tx = c.get(f"/api/days/{DAY}/queue").json()["items"][0]["tx_id"]
        assert review(c, tx, ANN).status_code == 201
        assert len(c.get("/api/reviews", params={"day": DAY}).json()) == 1   # 방문자 ID는 무시, 한 공간


@pytest.mark.parametrize("value,expected", [("1", True), ("true", True), ("0", False), ("", False)])
def test_env_switch(monkeypatch, value, expected):
    monkeypatch.setenv("WHITEEYE_PUBLIC_DEMO", value)
    monkeypatch.setenv("WHITEEYE_ADMIN_TOKEN", "")
    s = Settings.from_env()
    assert s.public_demo is expected
    assert s.admin_token is None   # 빈 값이면 아무도 발표자가 아님
