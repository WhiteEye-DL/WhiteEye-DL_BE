"""읽기 전용 모드 (WHITEEYE_READ_ONLY=1) — 공개 시연 서버에서 외부 사람이 재생 · 의견 · 보고서를 바꾸지 못하게.

Tailscale Funnel로 들어온 요청은 로컬 요청과 구별할 헤더가 없어서, 켜면 모든 쓰기를 막고 읽기만 남긴다.
"""
import pytest
from fastapi.testclient import TestClient

from whiteeye_be.api import create_app
from whiteeye_be.bus import MemoryBus
from whiteeye_be.config import Settings

from .conftest import K

DAY = "2022-09-09"

WRITES = [
    ("post", "/api/replay/load", {"day": DAY}),
    ("post", "/api/replay/play", None),
    ("post", "/api/replay/pause", None),
    ("post", "/api/replay/speed", {"minutes_per_sec": 60}),
    ("post", "/api/transactions/1/review-assist", None),
    ("post", "/api/reports", {"tx_id": "1"}),
    ("put", "/api/reports/R-1", {"base_version": 1}),
    ("post", "/api/reviews", {"tx_id": "1", "decision": "dismiss"}),
]


@pytest.fixture
def ro_client(serve_dir, tmp_path):
    s = Settings(k=K, data_dir=serve_dir, db_path=tmp_path / "reviews.sqlite", read_only=True)
    app = create_app(s, bus=MemoryBus(), start_ticker=False, start_consumers=False)
    with TestClient(app) as c:
        yield c


@pytest.mark.parametrize("method,path,body", WRITES, ids=[f"{m} {p}" for m, p, _ in WRITES])
def test_writes_are_refused(ro_client, method, path, body):
    r = getattr(ro_client, method)(path, json=body) if body is not None else getattr(ro_client, method)(path)
    assert r.status_code == 403
    assert "읽기 전용" in r.json()["detail"]


def test_refused_write_changes_nothing(ro_client):
    def state():
        out = ro_client.get("/api/replay/state").json()
        out.pop("lag_seconds")   # 실제 시간에 따라 바뀌는 값
        return out

    before = state()
    ro_client.post("/api/replay/load", json={"day": DAY})
    ro_client.post("/api/replay/play")
    assert state() == before
    assert ro_client.get("/api/reviews", params={"day": DAY}).json() == []


def test_reads_still_work(ro_client):
    assert ro_client.get("/api/days").status_code == 200
    assert ro_client.get("/api/replay/state").status_code == 200
    assert ro_client.get("/metrics").status_code == 200
    with ro_client.websocket_connect("/ws/replay") as ws:
        assert ws.receive_json()["type"] == "snapshot"


def test_cors_preflight_is_not_blocked(ro_client):
    """브라우저가 POST 전에 보내는 OPTIONS는 그대로 — 막히는 건 실제 쓰기 요청이고, 화면은 403 안내를 받는다"""
    r = ro_client.options("/api/reviews", headers={"Origin": "https://example.com", "Access-Control-Request-Method": "POST"})
    assert r.status_code == 200


def test_refusal_carries_cors_header(ro_client):
    """Vercel 화면(다른 출처)이 403 안내 문구를 읽으려면 CORS 헤더가 있어야 한다"""
    r = ro_client.post("/api/replay/play", headers={"Origin": "https://example.com"})
    assert r.status_code == 403
    assert r.headers.get("access-control-allow-origin") == "*"


def test_refused_writes_are_counted(ro_client):
    ro_client.post("/api/replay/play")
    text = ro_client.get("/metrics").text
    assert 'whiteeye_write_refused_total{route="/api/replay/play"} 1.0' in text


@pytest.fixture
def admin_client(serve_dir, tmp_path):
    s = Settings(k=K, data_dir=serve_dir, db_path=tmp_path / "reviews.sqlite", read_only=True, admin_token="s3cret")
    app = create_app(s, bus=MemoryBus(), start_ticker=False, start_consumers=False)
    with TestClient(app) as c:
        yield c


def test_admin_token_lets_presenter_prepare(admin_client):
    """발표자는 이 PC에서 토큰을 붙여 재생 위치를 맞춘다 — 화면(FE)은 토큰을 보내지 않으니 외부는 그대로 읽기만"""
    assert admin_client.post("/api/replay/load", json={"day": DAY},
                             headers={"X-WhiteEye-Admin-Token": "s3cret"}).status_code == 200
    assert admin_client.get("/api/replay/state").json()["day"] == DAY
    assert admin_client.post("/api/replay/play").status_code == 403
    assert admin_client.post("/api/replay/play", headers={"X-WhiteEye-Admin-Token": "wrong"}).status_code == 403
    assert admin_client.post("/api/replay/play", headers={"X-WhiteEye-Admin-Token": ""}).status_code == 403


def test_empty_admin_token_setting_opens_nothing(serve_dir, tmp_path, monkeypatch):
    monkeypatch.setenv("WHITEEYE_ADMIN_TOKEN", "")
    assert Settings.from_env().admin_token is None


def test_default_allows_writes(serve_dir, tmp_path):
    s = Settings(k=K, data_dir=serve_dir, db_path=tmp_path / "reviews.sqlite")
    assert s.read_only is False
    app = create_app(s, bus=MemoryBus(), start_ticker=False, start_consumers=False)
    with TestClient(app) as c:
        assert c.post("/api/replay/load", json={"day": DAY}).status_code == 200


@pytest.mark.parametrize("value,expected", [("1", True), ("true", True), ("0", False), ("", False)])
def test_env_switch(monkeypatch, value, expected):
    monkeypatch.setenv("WHITEEYE_READ_ONLY", value)
    assert Settings.from_env().read_only is expected
