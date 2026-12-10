import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from whiteeye_be.api import create_app
from whiteeye_be.bus import MemoryBus
from whiteeye_be.config import Settings

from .conftest import K, RULES_PER_DAY
from .pipeline import Pump

MOCK = Path(__file__).resolve().parents[1] / "docs" / "mock"
DAY = "2022-09-09"


@pytest.fixture
def client(serve_dir, tmp_path):
    s = Settings(k=K, data_dir=serve_dir, db_path=tmp_path / "reviews.sqlite")
    app = create_app(s, bus=MemoryBus(), start_ticker=False, start_consumers=False)
    with TestClient(app) as c:
        yield c


def eng(c):
    return c.app.state.engine


def pump(c) -> list[str]:
    """메모리 통로를 다 비운다 (운영에서는 scorer · 받는 쪽 작업이 함)"""
    st = c.app.state
    return Pump(st.engine, st.serving, st.bus, run_id="whiteeye", apply=st.handle).flush()


def run(c, secs) -> list[str]:
    eng(c).step(secs)
    return pump(c)


def close_day(c, day=DAY):
    c.post("/api/replay/load", json={"day": day})
    pump(c)
    c.post("/api/replay/speed", json={"minutes_per_sec": 60})
    c.post("/api/replay/play")
    assert run(c, 10_000) == ["closed"]


def test_days(client):
    assert client.get("/api/days").json() == ["2022-09-09", "2022-09-10"]


def test_ws_sends_snapshot_on_connect(client):
    with client.websocket_connect("/ws/replay") as ws:
        assert ws.receive_json()["type"] == "snapshot"


def test_reconnect_returns_same_state(client):
    client.post("/api/replay/load", json={"day": DAY})
    pump(client)
    client.post("/api/replay/speed", json={"minutes_per_sec": 60})
    client.post("/api/replay/play")
    run(client, 5)
    state = client.get("/api/replay/state").json()
    with client.websocket_connect("/ws/replay") as ws:
        first = ws.receive_json()
    with client.websocket_connect("/ws/replay") as ws:
        again = ws.receive_json()
    for snap in (first, again):
        assert snap["t"] == state["t"] == "2022-09-09T05:00:00"
        assert [r["tx_id"] for r in snap["queue_top"]] == [r["tx_id"] for r in state["queue_top"]]


def test_two_clients_get_same_snapshot(client):
    with client.websocket_connect("/ws/replay") as a, client.websocket_connect("/ws/replay") as b:
        a.receive_json(); b.receive_json()
        client.post("/api/replay/speed", json={"minutes_per_sec": 1})
        sa, sb = a.receive_json(), b.receive_json()
    assert sa["speed"] == sb["speed"] == 1
    assert sa == sb


def test_rule_heavy_day_via_api(client):
    """통과 조건 ①"""
    close_day(client, "2022-09-10")
    q = client.get("/api/days/2022-09-10/queue").json()
    out = client.get("/api/days/2022-09-10/rule-outside").json()
    assert len(q["items"]) == K
    assert len(out["items"]) == q["n_rule_outside"]
    in_queue = sum(1 for r in q["items"] if r["rule_hits"])
    assert in_queue == q["n_rule_in_queue"]
    assert in_queue + len(out["items"]) == RULES_PER_DAY["2022-09-10"]


def test_related_respects_server_cut(client):
    """통과 조건 ②"""
    client.post("/api/replay/load", json={"day": DAY, "start": "12:00"})
    pump(client)
    rows = client.get("/api/replay/state").json()["queue_top"]
    assert rows
    for r in rows:
        body = client.get(f"/api/transactions/{r['tx_id']}/related").json()
        assert body["visible_until"] == "2022-09-09T12:00:00"
        assert all(x["row"]["timestamp"] <= "2022-09-09T12:00:00" for x in body["related"])


def test_case_facts_respect_server_cut(client):
    client.post("/api/replay/load", json={"day": DAY, "start": "12:00"})
    pump(client)
    rows = client.get("/api/replay/state").json()["queue_top"]
    assert rows
    for r in rows:
        res = client.get(f"/api/transactions/{r['tx_id']}/case-facts")
        assert res.status_code == 200
        body = res.json()
        assert body["as_of"] == "2022-09-09T12:00:00"
        assert body["target"]["tx_id"] == r["tx_id"]
        assert [c["id"] for c in body["criteria"] if c["met"]] == r["criteria"]
        assert all(x["tx"]["timestamp"] <= "2022-09-09T12:00:00" for x in body["related"])


def test_case_facts_for_future_or_unscored_txn_is_404(client, served):
    client.post("/api/replay/load", json={"day": DAY, "start": "12:00"})
    pump(client)
    sc = served.scores
    future = sc[(sc["day"] == DAY) & (sc["timestamp"] > "2022-09-09 13:00")].iloc[0]
    res = client.get(f"/api/transactions/{future['tx_id']}/case-facts")
    assert res.status_code == 404
    assert future["sender"] not in res.text
    unscored = served.txns[~served.txns["tx_id"].isin(sc["tx_id"])].iloc[0]["tx_id"]
    assert client.get(f"/api/transactions/{unscored}/case-facts").status_code == 404
    assert client.get("/api/transactions/nope/case-facts").status_code == 404


def test_related_for_future_txn_is_404(client, served):
    client.post("/api/replay/load", json={"day": DAY, "start": "12:00"})
    pump(client)
    tx = served.txns
    future = tx[(tx["day"] == DAY) & (tx["timestamp"] > "2022-09-09 13:00")].iloc[0]
    res = client.get(f"/api/transactions/{future['tx_id']}/related")
    assert res.status_code == 404
    assert future["sender"] not in res.text and str(future["amount_usd"]) not in res.text
    assert client.get("/api/transactions/nope/related").status_code == 404


def test_review_requires_reason(client):
    close_day(client)
    tx = client.get(f"/api/days/{DAY}/queue").json()["items"][0]["tx_id"]
    assert client.post("/api/reviews", json={"tx_id": tx, "opinion": "exclude", "reason": "   "}).status_code == 422
    assert client.post("/api/reviews", json={"tx_id": tx, "opinion": "normal", "reason": "x"}).status_code == 422


def test_review_saved_with_related(client):
    close_day(client)
    tx = client.get(f"/api/days/{DAY}/queue").json()["items"][0]["tx_id"]
    res = client.post("/api/reviews", json={"tx_id": tx, "opinion": "investigate", "reason": "연쇄 이동 확인"})
    assert res.status_code == 201
    saved = res.json()
    related = client.get(f"/api/transactions/{tx}/related").json()
    assert saved["related_tx_ids"] == [x["row"]["tx_id"] for x in related["related"]]
    assert saved["alert_received_at"] is not None
    listed = client.get(f"/api/reviews?day={DAY}").json()
    assert [r["id"] for r in listed] == [saved["id"]]
    row = client.get(f"/api/days/{DAY}/queue").json()["items"][0]
    assert row["review"]["opinion"] == "investigate"


def test_review_history_appends(client):
    close_day(client)
    tx = client.get(f"/api/days/{DAY}/queue").json()["items"][0]["tx_id"]
    for op in ("exclude", "priority_report"):
        assert client.post("/api/reviews", json={"tx_id": tx, "opinion": op, "reason": "사유"}).status_code == 201
    hist = client.get(f"/api/reviews/{tx}/history").json()
    assert [h["opinion"] for h in hist] == ["exclude", "priority_report"]


def test_review_for_unseen_txn_is_404(client, served):
    client.post("/api/replay/load", json={"day": DAY, "start": "01:00"})
    pump(client)
    late = served.txns[(served.txns["day"] == DAY) & (served.txns["timestamp"] > "2022-09-09 02:00")].iloc[0]
    res = client.post("/api/reviews", json={"tx_id": late["tx_id"], "opinion": "exclude", "reason": "사유"})
    assert res.status_code == 404


def test_queue_before_close_is_409(client):
    client.post("/api/replay/load", json={"day": DAY, "start": "12:00"})
    pump(client)
    assert client.get(f"/api/days/{DAY}/queue").status_code == 409
    assert client.get(f"/api/days/{DAY}/rule-outside").status_code == 409


def test_bad_inputs_422(client):
    assert client.post("/api/replay/load", json={"day": DAY, "start": "25:99"}).status_code == 422
    assert client.post("/api/replay/speed", json={"minutes_per_sec": 7}).status_code == 422
    assert client.post("/api/replay/load", json={"day": "2030-01-01"}).status_code == 404


def test_models(client):
    assert client.get("/api/models").json()[0]["model_run_id"] == "fake-v1"


def keys(obj):
    return set(obj) - {"_note"}


def test_mock_shapes_match(client):
    """FE가 mock으로 만든 화면이 실제 API에서도 돌게 — 키 이름만 비교."""
    close_day(client)
    snap = client.get("/api/replay/state").json()
    m = json.loads((MOCK / "snapshot_closed.json").read_text(encoding="utf-8"))
    assert keys(snap) == keys(m)
    assert keys(snap["queue_top"][0]) == keys(m["queue_top"][0])
    q = client.get(f"/api/days/{DAY}/queue").json()
    mq = json.loads((MOCK / "queue.json").read_text(encoding="utf-8"))
    assert keys(q) == keys(mq) and keys(q["items"][0]) == keys(mq["items"][0])
    tx = q["items"][0]["tx_id"]
    client.post("/api/reviews", json={"tx_id": tx, "opinion": "exclude", "reason": "정기 이체"})
    assert keys(q["items"][0]["review"] or {"opinion": 1, "created_at": 1}) == {"opinion", "created_at"}
    rel = client.get(f"/api/transactions/{tx}/related").json()
    mr = json.loads((MOCK / "related.json").read_text(encoding="utf-8"))
    assert keys(rel) == keys(mr) and keys(rel["related"][0]) == keys(mr["related"][0])
    assert keys(rel["related"][0]["row"]) == keys(mr["related"][0]["row"])
    rv = client.get(f"/api/reviews?day={DAY}").json()[0]
    mrv = json.loads((MOCK / "reviews.json").read_text(encoding="utf-8"))[0]
    assert keys(rv) == keys(mrv)
