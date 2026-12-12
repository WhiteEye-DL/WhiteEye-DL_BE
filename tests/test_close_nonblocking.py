"""마감 계산 중에도 API가 답하는지 — 운영과 같은 비동기 받기 작업으로 확인한다."""
import threading
import time

import pytest
from fastapi.testclient import TestClient

from whiteeye_be import replay
from whiteeye_be.api import create_app
from whiteeye_be.bus import MemoryBus
from whiteeye_be.config import Settings

from .conftest import K

DAY = "2022-09-09"


@pytest.fixture
def slow_close(monkeypatch):
    """마감 계산이 시작되면 started를 켜고, release를 켤 때까지 끝내지 않는다"""
    started, release = threading.Event(), threading.Event()
    real = replay.close_day

    def close_day(*a):
        started.set()
        assert release.wait(20)
        return real(*a)

    monkeypatch.setattr(replay, "close_day", close_day)
    yield started, release
    release.set()


@pytest.fixture
def client(serve_dir, tmp_path, slow_close):
    s = Settings(k=K, data_dir=serve_dir, db_path=tmp_path / "reviews.sqlite", tick_seconds=0.05, scorer_in_app=True)
    with TestClient(create_app(s, bus=MemoryBus())) as c:
        yield c
        slow_close[1].set()


def start_closing(c, started):
    """하루 끝 무렵부터 재생해 마감 계산에 들어가게 한다"""
    c.post("/api/replay/load", json={"day": DAY, "start": "23:50"})
    c.post("/api/replay/speed", json={"minutes_per_sec": 60})
    c.post("/api/replay/play")
    assert started.wait(20)


def wait_closed(c, want=True):
    for _ in range(200):
        if c.get("/api/replay/state").json()["closed"] is want:
            return True
        time.sleep(0.05)
    return False


def test_api_answers_while_closing(client, slow_close):
    started, release = slow_close
    start_closing(client, started)
    st = client.get("/api/replay/state").json()            # 이벤트 루프가 막혀 있으면 여기서 돌아오지 않는다
    assert st["closed"] is False and st["t"] == "2022-09-10T00:00:00"
    assert client.get(f"/api/days/{DAY}/queue").status_code == 409
    release.set()
    assert wait_closed(client)
    assert len(client.get(f"/api/days/{DAY}/queue").json()["items"]) == K


def test_reload_while_closing_drops_old_close(client, slow_close):
    started, release = slow_close
    start_closing(client, started)
    client.post("/api/replay/load", json={"day": DAY, "start": "01:00"})
    release.set()
    t0 = time.time()
    while (st := client.get("/api/replay/state").json())["processed"] == 0 and time.time() - t0 < 20:
        time.sleep(0.05)
    assert st["processed"] > 0                              # 받기 작업이 살아 있어 새 재생을 이어서 받는다
    assert st["closed"] is False and st["t"] == "2022-09-09T01:00:00"
