"""연구 결과 읽기 전용 API — 공통 연동 명세 INTERFACE §7-3 (AI → BE → FE, 사전 계산 정적 파일)."""
import copy
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from whiteeye_be.api import create_app
from whiteeye_be.bus import MemoryBus
from whiteeye_be.config import Settings
from whiteeye_be.research import ResearchResultsError, load_research

from .conftest import K

MOCK = Path(__file__).resolve().parents[1] / "docs" / "mock" / "research"


def _run(run_id="a-070-e1", scenario="A", status="preliminary", tx_ids=(11, 12)):
    manifest = {
        "run_id": run_id, "bank_id": "070", "scenario": scenario, "model_id": "E1-LightGBM",
        "data_version": "common_v1", "split_version": "common_v1", "model_version": "v1",
        "feature_set": "f1", "seeds": [42], "training_scope": "070 관여 9/2~5",
        "evaluation_scope": "070 관여 9/7~8", "candidate_count": 99452, "status": status,
        "created_at": "2026-12-12T10:00:00+09:00",
    }
    metrics = [{
        "bank_id": "070", "scenario": scenario, "model_id": "E1-LightGBM", "day": day, "k": 500,
        "k_ratio": 0.01, "n_candidates": 49726, "n_positives": 3, "n_reviewed": 500, "n_tp": 1,
        "n_fp": 499, "ap": 0.01, "recall_at_k": 0.33, "precision_at_k": 0.002,
        "n_observable_patterns": 0, "n_detected_patterns": 0, "status": status, "run_id": run_id,
    } for day in ("2022-09-07", "2022-09-08")]
    cases = [{
        "bank_id": "070", "tx_id": tx, "day": "2022-09-07", "scenario": scenario,
        "model_id": "E1-LightGBM", "rank_in_bank": i + 1,
        "rank_global": 1029 + i if scenario == "C-ref" else None, "score": 0.9 - i / 10,
        "in_top_k": True, "k": 500, "as_of": "2022-09-07T23:59",
        "observation_scope": "all_banks" if scenario == "C-ref" else "bank_involved",
        "status": status, "run_id": run_id,
    } for i, tx in enumerate(tx_ids)]
    return {"manifest": manifest, "metrics": metrics, "case_comparison": cases}


def _write(d, name, doc):
    """묶음 하나 = `<name>.manifest.json` · `.metrics.json` · `.case_comparison.json` (AI result_contract 배치)"""
    d.mkdir(exist_ok=True)
    for part, value in doc.items():
        (d / f"{name}.{part}.json").write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")


@pytest.fixture
def research_dir(tmp_path):
    d = tmp_path / "research"
    _write(d, "a", _run())
    _write(d, "cref", _run("cref-070", "C-ref", "reference", tx_ids=(11,)))
    return d


@pytest.fixture
def client(serve_dir, tmp_path, research_dir):
    s = Settings(k=K, data_dir=serve_dir, db_path=tmp_path / "r.sqlite", research_dir=research_dir)
    with TestClient(create_app(s, bus=MemoryBus(), start_ticker=False, start_consumers=False)) as c:
        yield c


def test_lists_runs_metrics_and_cases(client):
    runs = client.get("/api/research/runs").json()
    assert [r["run_id"] for r in runs] == ["a-070-e1", "cref-070"]
    assert len(client.get("/api/research/metrics").json()) == 4
    assert len(client.get("/api/research/case-comparison").json()) == 3


def test_filters(client):
    m = client.get("/api/research/metrics", params={"scenario": "A", "day": "2022-09-08"}).json()
    assert [(r["run_id"], r["day"]) for r in m] == [("a-070-e1", "2022-09-08")]
    c = client.get("/api/research/case-comparison", params={"tx_id": 11}).json()
    assert sorted(r["scenario"] for r in c) == ["A", "C-ref"]
    assert client.get("/api/research/runs", params={"bank_id": "012"}).json() == []


def test_no_research_dir_gives_empty_lists(serve_dir, tmp_path):
    s = Settings(k=K, data_dir=serve_dir, db_path=tmp_path / "r.sqlite")
    with TestClient(create_app(s, bus=MemoryBus(), start_ticker=False, start_consumers=False)) as c:
        for path in ("runs", "metrics", "case-comparison"):
            assert c.get(f"/api/research/{path}").json() == []


@pytest.mark.parametrize("break_it, msg", [
    (lambda d: d["metrics"][0].update(true_label=1), "metrics"),                  # 정답 라벨 금지
    (lambda d: d["case_comparison"][0].update(pattern_id="P1"), "case_comparison"),  # 패턴 ID 금지
    (lambda d: d["manifest"].update(bank_id=70), "manifest"),                     # 은행 ID는 문자열
    (lambda d: d["metrics"][0].update(run_id="다른-run"), "run_id"),             # manifest와 묶음 일치
    (lambda d: d["case_comparison"][0].update(scenario="B1"), "scenario"),
    (lambda d: d["case_comparison"][0].update(rank_global=5), "rank_global"),    # C-ref 전용
    (lambda d: d["metrics"][0].update(status="final"), "status"),                # 묶음 안 상태 하나
])
def test_bad_file_stops_at_load(tmp_path, break_it, msg):
    doc = copy.deepcopy(_run())
    break_it(doc)
    _write(tmp_path / "r", "bad", doc)
    with pytest.raises(ResearchResultsError, match=msg):
        load_research(tmp_path / "r")



def test_pooled_eval_days_load(tmp_path):
    """메인 실험(전체 은행 통합 학습 · 은행 시야 평가, spec v0.6.2) — 평가 구간 9/9~18"""
    doc = _run("pooled-001-gine-gan", "pooled", "final")
    for row in doc["metrics"] + doc["case_comparison"]:
        row["bank_id"] = "001"
    doc["manifest"]["bank_id"] = "001"
    doc["metrics"][0]["day"], doc["metrics"][1]["day"] = "2022-09-09", "all"
    doc["case_comparison"][0]["day"] = "2022-09-18"
    _write(tmp_path / "r", "p", doc)
    res = load_research(tmp_path / "r")
    assert {m["day"] for m in res.metrics} == {"2022-09-09", "all"}
    assert res.runs[0]["scenario"] == "pooled"


@pytest.mark.parametrize("day", ["2022-09-06", "2022-09-19", "all"])
def test_case_day_outside_eval_rejected(tmp_path, day):
    doc = _run()
    doc["case_comparison"][0]["day"] = day
    _write(tmp_path / "r", "a", doc)
    with pytest.raises(ResearchResultsError, match="case_comparison"):
        load_research(tmp_path / "r")


def test_duplicate_run_id_rejected(tmp_path):
    _write(tmp_path / "r", "a", _run())
    _write(tmp_path / "r", "b", _run())
    with pytest.raises(ResearchResultsError, match="run_id"):
        load_research(tmp_path / "r")


def test_missing_dir_is_an_error(tmp_path):
    with pytest.raises(ResearchResultsError, match="없음"):
        load_research(tmp_path / "없음")


def test_not_run_rows_keep_nulls(tmp_path):
    doc = _run(status="not_run")
    for row in doc["metrics"]:
        for k in ("k_ratio", "n_positives", "n_reviewed", "n_tp", "n_fp", "ap", "recall_at_k",
                  "precision_at_k", "n_observable_patterns", "n_detected_patterns"):
            row[k] = None
    _write(tmp_path / "r", "a", doc)
    res = load_research(tmp_path / "r")
    assert res.metrics[0]["ap"] is None and res.metrics[0]["status"] == "not_run"


def test_missing_part_rejected(tmp_path):
    _write(tmp_path / "r", "a", _run())
    (tmp_path / "r" / "a.metrics.json").unlink()
    with pytest.raises(ResearchResultsError, match="a.metrics.json"):
        load_research(tmp_path / "r")


def test_folder_layout(tmp_path):
    """`<run_id>/manifest.json` 배치도 읽는다 (AI contract_check와 같음)"""
    d = tmp_path / "r" / "a-070-e1"
    d.mkdir(parents=True)
    for part, value in _run().items():
        (d / f"{part}.json").write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
    assert [r["run_id"] for r in load_research(tmp_path / "r").runs] == ["a-070-e1"]


def test_ai_fixtures_load():
    """AI result_contract fixture 4세트(가짜 숫자)가 그대로 통과한다"""
    res = load_research(Path(__file__).parent / "research_fixtures")
    assert sorted(r["scenario"] + ":" + r["status"] for r in res.runs) == [
        "A:not_run", "A:preliminary", "B1:not_run", "C-ref:reference"]
    assert all(r.get("rank_global") is None for r in res.case_comparison if r["scenario"] != "C-ref")


def test_mock_is_a_valid_bundle():
    """docs/mock/research 는 공통 명세 예시를 묶음 파일로 나눈 것"""
    res = load_research(MOCK)
    assert [r["status"] for r in res.runs] == ["not_run"]
    flat = MOCK.parent
    for name, rows in [("research_runs.json", res.runs), ("research_metrics.json", res.metrics),
                       ("research_case_comparison.json", res.case_comparison)]:
        assert json.loads((flat / name).read_text(encoding="utf-8")) == rows   # 세 경로의 응답 mock


def test_openapi_file_is_current():
    """docs/openapi.json(Swagger)은 지금 코드와 같아야 함 — 어긋나면 `python -m whiteeye_be.openapi_docs`"""
    from whiteeye_be.openapi_docs import OPENAPI_FILE, dump
    assert json.loads(OPENAPI_FILE.read_text(encoding="utf-8")) == json.loads(dump())


def test_swagger_ui_and_tags(client):
    assert client.get("/docs").status_code == 200
    spec = client.get("/openapi.json").json()
    assert spec["info"]["version"] == "3.8"
    op = spec["paths"]["/api/research/metrics"]["get"]
    assert op["tags"] == ["연구 결과"]
    assert op["responses"]["200"]["content"]["application/json"]["example"][0]["status"] == "not_run"


def test_status_filter_on_metrics_and_cases(client):
    """대천 #31 리뷰: status 조건이 조용히 무시되면 예비 행이 확정처럼 섞인다."""
    m = client.get("/api/research/metrics", params={"status": "reference"}).json()
    assert m and {r["status"] for r in m} == {"reference"}
    c = client.get("/api/research/case-comparison", params={"status": "reference"}).json()
    assert c and {r["status"] for r in c} == {"reference"}
    assert client.get("/api/research/metrics", params={"status": "final"}).json() == []


def test_app_starts_without_mock_folder(serve_dir, tmp_path, monkeypatch):
    """대천 #31 리뷰: 이미지에 docs/mock이 없어도 API는 떠야 한다(응답 예시만 빠짐)."""
    from whiteeye_be import openapi_docs
    monkeypatch.setattr(openapi_docs, "MOCK", tmp_path / "no-mock")
    s = Settings(k=K, data_dir=serve_dir, db_path=tmp_path / "r.sqlite")
    with TestClient(create_app(s, bus=MemoryBus(), start_ticker=False, start_consumers=False)) as c:
        assert c.get("/api/days").status_code == 200
        assert c.get("/openapi.json").status_code == 200


def test_docker_image_carries_mock_examples():
    """Dockerfile이 docs/mock을 복사하고 .dockerignore가 그 폴더를 빼지 않는다."""
    root = Path(__file__).resolve().parents[1]
    assert "COPY docs/mock ./docs/mock" in (root / "Dockerfile").read_text(encoding="utf-8")
    assert "!docs/mock" in (root / ".dockerignore").read_text(encoding="utf-8").split()
