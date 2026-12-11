"""모의 보고서 저장 · 수정 · 버전 API (공통 연동 명세 §4 · §5).

스키마 `tests/spec_schemas/report_draft · validation_result`는 WhiteEye-DL.github.io `docs/common-spec` bbe03ca에서 복사했다.
"""
import json
import sqlite3
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator
from referencing import Registry, Resource

from whiteeye_be.reports import DISCLAIMER, TEMPLATE_AUTHOR

from .test_api import DAY, client, close_day, pump  # noqa: F401  (client는 fixture)

SCHEMAS = Path(__file__).parent / "spec_schemas"


def _validator() -> Draft202012Validator:
    docs = {p.name: json.loads(p.read_text(encoding="utf-8")) for p in SCHEMAS.glob("*.json")}
    registry = Registry().with_resources(
        (doc["$id"], Resource.from_contents(doc)) for doc in docs.values())
    return Draft202012Validator(docs["report_draft.schema.json"], registry=registry)


def _reviewed_tx(c, opinion="priority_report", reason="연쇄 이동 확인"):
    close_day(c)
    tx = c.get(f"/api/days/{DAY}/queue").json()["items"][0]["tx_id"]
    assert c.post("/api/reviews", json={"tx_id": tx, "opinion": opinion, "reason": reason}).status_code == 201
    return tx


def test_report_needs_reviewer_opinion(client):
    close_day(client)
    tx = client.get(f"/api/days/{DAY}/queue").json()["items"][0]["tx_id"]
    res = client.post("/api/reports", json={"tx_id": tx})
    assert res.status_code == 409


def test_report_v1_follows_spec_and_case_facts(client):
    tx = _reviewed_tx(client)
    res = client.post("/api/reports", json={"tx_id": tx})
    assert res.status_code == 201
    r = res.json()
    _validator().validate(r)
    facts = client.get(f"/api/transactions/{tx}/case-facts").json()
    assert (r["tx_id"], r["case_id"], r["as_of"]) == (tx, facts["case_id"], facts["as_of"])
    assert (r["version"], r["status"], r["previous_version"]) == (1, "draft", None)
    assert (r["author"], r["reviewer"]) == (TEMPLATE_AUTHOR, None)
    assert r["disclaimer"] == DISCLAIMER
    assert "실제 FIU 보고 양식이 아니" in DISCLAIMER and "범죄를 확정하지 않" in DISCLAIMER
    assert list(r["sections"]) == ["1_institution", "2_date_place", "3_counterparty",
                                   "4_transaction", "5_suspicion_basis", "6_analysis_notes"]
    basis = r["sections"]["5_suspicion_basis"]
    assert [c["id"] for c in basis["criteria"]] == [c["id"] for c in facts["criteria"] if c["met"]]
    assert (basis["model_score"], basis["rank_in_day"]) == (facts["score"], facts["rank_in_day"])
    assert basis["reviewer_opinion"]["opinion"] == "priority_report"
    assert basis["reviewer_opinion"]["reason"] == "연쇄 이동 확인"
    assert r["sections"]["3_counterparty"] == {"sender": facts["target"]["sender"],
                                               "receiver": facts["target"]["receiver"]}
    assert r["sections"]["6_analysis_notes"]["unknowns"] == facts["unknowns"]
    assert r["validation"] == {"ok": True, "issues": []}


def test_report_uses_latest_opinion(client):
    tx = _reviewed_tx(client, opinion="exclude", reason="정상 급여")
    client.post("/api/reviews", json={"tx_id": tx, "opinion": "investigate", "reason": "다시 봄"})
    basis = client.post("/api/reports", json={"tx_id": tx}).json()["sections"]["5_suspicion_basis"]
    assert basis["reviewer_opinion"]["opinion"] == "investigate"


def test_second_report_for_same_tx_is_409(client):
    tx = _reviewed_tx(client)
    first = client.post("/api/reports", json={"tx_id": tx}).json()
    res = client.post("/api/reports", json={"tx_id": tx})
    assert res.status_code == 409
    assert first["report_id"] in res.json()["detail"]


def test_edit_adds_version_and_keeps_old(client):
    tx = _reviewed_tx(client)
    v1 = client.post("/api/reports", json={"tx_id": tx}).json()
    rid = v1["report_id"]
    res = client.put(f"/api/reports/{rid}", json={
        "author": "담당자A", "reviewer_narrative": "담당자가 고친 서술", "edit_reason": "관련 거래 설명 보충",
        "notes": "계좌 개설일 확인 필요", "base_version": 1})
    assert res.status_code == 200
    v2 = res.json()
    _validator().validate(v2)
    assert (v2["version"], v2["previous_version"], v2["status"]) == (2, 1, "revised")
    assert v2["author"] == "담당자A"
    assert v2["sections"]["5_suspicion_basis"]["reviewer_narrative"] == "담당자가 고친 서술"
    assert v2["edit_reason"] == "관련 거래 설명 보충"
    assert v2["sections"]["6_analysis_notes"]["notes"] == "계좌 개설일 확인 필요"
    # 사실 칸은 수정으로 바뀌지 않는다
    for k in ("2_date_place", "3_counterparty", "4_transaction"):
        assert v2["sections"][k] == v1["sections"][k]
    v3 = client.put(f"/api/reports/{rid}", json={
        "author": "담당자A", "reviewer": "책임자B", "status": "reviewed", "base_version": 2}).json()
    assert (v3["version"], v3["reviewer"], v3["status"]) == (3, "책임자B", "reviewed")
    assert v3["sections"]["5_suspicion_basis"]["reviewer_narrative"] == "담당자가 고친 서술"  # 안 보낸 칸은 이전 값
    versions = client.get(f"/api/reports/{rid}/versions").json()
    assert [v["version"] for v in versions] == [1, 2, 3]
    assert versions[0] == v1
    assert client.get(f"/api/transactions/{tx}/report").json() == v3


def test_author_cannot_review_own_version(client):
    tx = _reviewed_tx(client)
    rid = client.post("/api/reports", json={"tx_id": tx}).json()["report_id"]
    res = client.put(f"/api/reports/{rid}", json={"author": "담당자A", "reviewer": "담당자A", "base_version": 1})
    assert res.status_code == 422
    res = client.put(f"/api/reports/{rid}", json={"author": "담당자A", "status": "reviewed", "base_version": 1})
    assert res.status_code == 422  # 검토 완료에는 검토자가 필요
    assert client.put(f"/api/reports/{rid}", json={"author": "  ", "base_version": 1}).status_code == 422
    assert [v["version"] for v in client.get(f"/api/reports/{rid}/versions").json()] == [1]


def test_reviewer_must_not_have_written_any_version(client):
    """바로 앞 버전 작성자만 보면, v2를 고친 사람이 v3에서 다른 이름 작성자와 함께 검토자가 될 수 있다."""
    tx = _reviewed_tx(client)
    rid = client.post("/api/reports", json={"tx_id": tx}).json()["report_id"]
    assert client.put(f"/api/reports/{rid}", json={"author": "담당자A", "reviewer_narrative": "고침", "edit_reason": "보충", "base_version": 1}).status_code == 200
    res = client.put(f"/api/reports/{rid}", json={"author": "담당자C", "reviewer": "담당자A", "status": "reviewed", "base_version": 2})
    assert res.status_code == 422
    assert "제82조" in res.json()["detail"]
    assert client.put(f"/api/reports/{rid}", json={
        "author": "담당자C", "reviewer": "책임자B", "status": "reviewed", "base_version": 2}).status_code == 200
    assert [v["version"] for v in client.get(f"/api/reports/{rid}/versions").json()] == [1, 2, 3]


def test_stale_base_version_is_409(client):
    tx = _reviewed_tx(client)
    rid = client.post("/api/reports", json={"tx_id": tx}).json()["report_id"]
    assert client.put(f"/api/reports/{rid}", json={"author": "A", "base_version": 1}).status_code == 200
    res = client.put(f"/api/reports/{rid}", json={"author": "B", "base_version": 1})
    assert res.status_code == 409
    assert [v["version"] for v in client.get(f"/api/reports/{rid}/versions").json()] == [1, 2]


def test_unknown_or_unseen_is_404(client, served):
    client.post("/api/replay/load", json={"day": DAY, "start": "01:00"})
    pump(client)
    late = served.txns[(served.txns["day"] == DAY) & (served.txns["timestamp"] > "2022-09-09 02:00")].iloc[0]
    assert client.post("/api/reports", json={"tx_id": late["tx_id"]}).status_code == 404
    assert client.get("/api/reports/R-nope/versions").status_code == 404
    assert client.put("/api/reports/R-nope", json={"author": "A", "base_version": 1}).status_code == 404
    assert client.get(f"/api/transactions/{late['tx_id']}/report").status_code == 404


def test_versions_are_never_overwritten_in_db(client):
    tx = _reviewed_tx(client)
    rid = client.post("/api/reports", json={"tx_id": tx}).json()["report_id"]
    client.put(f"/api/reports/{rid}", json={"author": "A", "reviewer_narrative": "x", "edit_reason": "보충", "base_version": 1})
    db = client.app.state.reports.db_path
    with sqlite3.connect(db) as c:
        with pytest.raises(sqlite3.IntegrityError):
            c.execute("INSERT INTO reports (report_id, version, tx_id, body, created_at) VALUES (?,1,?,'{}','')",
                      (rid, tx))
        rows = c.execute("SELECT version FROM reports WHERE report_id=? ORDER BY version", (rid,)).fetchall()
    assert rows == [(1,), (2,)]


def _report(client):
    tx = _reviewed_tx(client)
    return client.post("/api/reports", json={"tx_id": tx}).json()


def test_put_requires_base_version(client):
    rid = _report(client)["report_id"]
    res = client.put(f"/api/reports/{rid}", json={"author": "A", "notes": "x", "edit_reason": "보충"})
    assert res.status_code == 422


def test_generated_narrative_is_read_only(client):
    r = _report(client)
    rid, generated = r["report_id"], r["sections"]["5_suspicion_basis"]["narrative"]
    assert r["sections"]["5_suspicion_basis"]["reviewer_narrative"] == ""
    assert r["validation_state"] == "validated"
    # 생성 서술(narrative)은 PUT으로 고칠 수 없다
    bad = client.put(f"/api/reports/{rid}", json={"author": "A", "narrative": "덮어쓰기", "base_version": 1})
    assert bad.status_code == 422
    # 내용을 고치면 이유가 있어야 한다
    no_reason = client.put(f"/api/reports/{rid}", json={"author": "A", "reviewer_narrative": "보충", "base_version": 1})
    assert no_reason.status_code == 422
    v2 = client.put(f"/api/reports/{rid}", json={"author": "A", "reviewer_narrative": "보충",
                                                 "edit_reason": "관련 거래 설명", "base_version": 1}).json()
    assert v2["sections"]["5_suspicion_basis"]["narrative"] == generated
    assert v2["validation_state"] == "needs_revalidation"   # 사람이 고친 글은 검증기를 거치지 않았다


# ---- 의견 작성자도 보고서 검토자가 될 수 없다 (FE #14 규칙과 맞춤, 업무규정 제82조 제2항) ----
def test_opinion_author_is_stored_and_carried_to_report(client):
    close_day(client)
    tx = client.get(f"/api/days/{DAY}/queue").json()["items"][0]["tx_id"]
    saved = client.post("/api/reviews", json={"tx_id": tx, "opinion": "investigate", "reason": "확인 필요",
                                              "by": "  담당자A "}).json()
    assert saved["by"] == "담당자A"
    assert client.get(f"/api/reviews/{tx}/history").json()[-1]["by"] == "담당자A"
    r = client.post("/api/reports", json={"tx_id": tx}).json()
    assert r["sections"]["5_suspicion_basis"]["reviewer_opinion"]["by"] == "담당자A"
    _validator().validate(r)


def test_opinion_author_cannot_review_report(client):
    close_day(client)
    tx = client.get(f"/api/days/{DAY}/queue").json()["items"][0]["tx_id"]
    client.post("/api/reviews", json={"tx_id": tx, "opinion": "investigate", "reason": "확인 필요", "by": "담당자A"})
    rid = client.post("/api/reports", json={"tx_id": tx}).json()["report_id"]
    res = client.put(f"/api/reports/{rid}", json={"author": "담당자C", "reviewer": "담당자A",
                                                    "status": "reviewed", "base_version": 1})
    assert res.status_code == 422 and "제82조" in res.json()["detail"]
    assert client.put(f"/api/reports/{rid}", json={"author": "담당자C", "reviewer": "책임자B",
                                                   "status": "reviewed", "base_version": 1}).status_code == 200


def test_opinion_without_author_still_works(client):
    """작성자를 안 보내는 기존 호출은 그대로 받는다(by는 null). 그때는 보고서 작성자만으로 검사한다."""
    tx = _reviewed_tx(client)
    assert client.get(f"/api/reviews/{tx}/history").json()[-1]["by"] is None
    rid = client.post("/api/reports", json={"tx_id": tx}).json()["report_id"]
    assert client.put(f"/api/reports/{rid}", json={"author": "담당자C", "reviewer": "책임자B",
                                                   "status": "reviewed", "base_version": 1}).status_code == 200


def test_blank_opinion_author_is_422(client):
    close_day(client)
    tx = client.get(f"/api/days/{DAY}/queue").json()["items"][0]["tx_id"]
    res = client.post("/api/reviews", json={"tx_id": tx, "opinion": "investigate", "reason": "확인", "by": "   "})
    assert res.status_code == 422
