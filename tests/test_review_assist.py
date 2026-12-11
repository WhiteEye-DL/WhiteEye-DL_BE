"""RAG 심사 의견 생성 · 검증 연결 (공통 연동 명세 §3 · §5, 계획 5단계)."""
import hashlib
import json

import pytest
from fastapi.testclient import TestClient

from whiteeye_be.api import create_app
from whiteeye_be.bus import MemoryBus
from whiteeye_be.config import Settings
from whiteeye_be.review_assist import StoredGenerator, TemplateGenerator, assist, template_opinion

from .conftest import K
from .test_api import DAY, close_day, pump
from .test_case_facts import _facts


@pytest.fixture
def facts():
    return _facts()


def test_template_opinion_passes_validator(facts):
    r = assist(facts, TemplateGenerator())
    assert r["status"] == "ready"
    assert all(i["severity"] == "warning" for i in r["validation"]["issues"])  # 인용 없음 경고만
    op = r["ai_assist"]
    assert op["ai_recommendation"] == "recommend_investigation"   # AI는 제외를 권고하지 않는다
    assert "opinion" not in op                                    # 담당자 결정 칸을 채우지 않는다
    assert [c["id"] for c in op["criteria"]] == [c["id"] for c in facts["criteria"] if c["met"]]
    assert op["generator"]["mode"] == "template"
    assert r["as_of"] == facts["as_of"]


def test_wrong_sentence_is_hidden_and_reported(facts, tmp_path):
    op = template_opinion(facts)
    t = facts["target"]
    bad = {"text": f"거래 TX{t['tx_id']}의 금액은 {t['amount_paid'] * 2:,.2f} {t['payment_currency']}입니다.",
           "refs": [f"tx:{t['tx_id']}.amount_paid", f"tx:{t['tx_id']}.payment_currency"]}
    op["facts"].append(bad)
    (tmp_path / f"{facts['case_id']}.json").write_text(json.dumps(op, ensure_ascii=False), encoding="utf-8")
    r = assist(facts, StoredGenerator(tmp_path))
    assert r["status"] == "blocked"
    assert bad["text"] not in [s["text"] for s in r["ai_assist"]["facts"]]
    hidden = [s for s in r["sentences"] if s["status"] == "blocked"]
    assert [s["text"] for s in hidden] == [bad["text"]] and hidden[0]["codes"]
    assert not r["validation"]["ok"]


def test_all_facts_failing_falls_back_to_template(facts, tmp_path):
    op = template_opinion(facts)
    t = facts["target"]
    op["facts"] = [{"text": f"거래 TX{t['tx_id']}의 금액은 1.00 {t['payment_currency']}입니다.",
                    "refs": [f"tx:{t['tx_id']}.amount_paid"]}]
    (tmp_path / f"{facts['case_id']}.json").write_text(json.dumps(op, ensure_ascii=False), encoding="utf-8")
    r = assist(facts, StoredGenerator(tmp_path))
    assert r["status"] == "blocked" and r["facts_replaced_by_template"]
    assert r["ai_assist"]["facts"] == template_opinion(facts)["facts"]


def test_ai_must_not_recommend_exclusion(facts, tmp_path):
    op = template_opinion(facts)
    op["ai_recommendation"] = "exclude"
    (tmp_path / f"{facts['case_id']}.json").write_text(json.dumps(op, ensure_ascii=False), encoding="utf-8")
    r = assist(facts, StoredGenerator(tmp_path))
    assert r["status"] == "failed" and r["ai_assist"] is None


def test_stored_missing_is_none(facts, tmp_path):
    assert StoredGenerator(tmp_path).generate(facts, []) is None


# ---- API ----
@pytest.fixture
def client(serve_dir, tmp_path):
    s = Settings(k=K, data_dir=serve_dir, db_path=tmp_path / "reviews.sqlite")
    app = create_app(s, bus=MemoryBus(), start_ticker=False, start_consumers=False)
    with TestClient(app) as c:
        yield c


def _first(c):
    close_day(c)
    return c.get(f"/api/days/{DAY}/queue").json()["items"][0]["tx_id"]


def test_review_assist_api_roundtrip(client):
    tx = _first(client)
    assert client.get(f"/api/transactions/{tx}/review-assist").status_code == 404
    res = client.post(f"/api/transactions/{tx}/review-assist")
    assert res.status_code == 200
    body = res.json()
    assert set(body) >= {"status", "ai_assist", "validation", "generated_at", "as_of"}
    assert "kb_version" not in body["validation"]
    assert body["as_of"] == client.get(f"/api/transactions/{tx}/case-facts").json()["as_of"]
    assert client.get(f"/api/transactions/{tx}/review-assist").json() == body
    # AI 권고는 담당자 의견으로 저장되지 않는다
    assert client.get(f"/api/reviews/{tx}/history").json() == []


def test_review_assist_for_unseen_is_404(client, served):
    client.post("/api/replay/load", json={"day": DAY, "start": "01:00"})
    pump(client)
    late = served.txns[(served.txns["day"] == DAY) & (served.txns["timestamp"] > "2022-09-09 02:00")].iloc[0]
    assert client.post(f"/api/transactions/{late['tx_id']}/review-assist").status_code == 404


def _law_file(tmp_path):
    chunk = {
        "id": "FTRA_Act-제4조-1", "law": "검증용 가상 조각", "no": "시험용",
        "effective": "2026-01-01", "article": "제4조", "title": "시험용",
        "part": 1, "parts": 1, "text": "거래 검토 근거를 기록한다.",
    }
    path = tmp_path / "laws.jsonl"
    path.write_text(json.dumps(chunk, ensure_ascii=False) + "\n", encoding="utf-8")
    return path, chunk


@pytest.mark.parametrize(("change", "error"), [
    ({}, None),
    ({"doc_id": "FTRA_Act-제4조-99"}, "CITATION_UNKNOWN_DOC"),
    ({"quote": "원문에 없는 인용입니다."}, "CITATION_QUOTE_MISMATCH"),
])
def test_review_assist_validates_stored_law_citations(serve_dir, tmp_path, monkeypatch, change, error):
    laws, chunk = _law_file(tmp_path)
    monkeypatch.setenv("WHITEEYE_REVIEW_GENERATOR", "stored")
    monkeypatch.setenv("WHITEEYE_REVIEW_STORE", str(tmp_path))
    monkeypatch.setenv("WHITEEYE_LAWS_PATH", str(laws))
    monkeypatch.setenv("WHITEEYE_DATA_DIR", str(serve_dir))
    monkeypatch.setenv("WHITEEYE_DB_PATH", str(tmp_path / "reviews.sqlite"))
    monkeypatch.setenv("WHITEEYE_K", str(K))
    settings = Settings.from_env()
    app = create_app(settings, bus=MemoryBus(), start_ticker=False, start_consumers=False)

    with TestClient(app) as c:
        tx = _first(c)
        facts = c.get(f"/api/transactions/{tx}/case-facts").json()
        opinion = template_opinion(facts)
        opinion["generator"].update(mode="subagent", kb_version="laws-original")
        citation = {"doc_id": chunk["id"], "article": chunk["article"], "quote": chunk["text"],
                    "purpose": "검토 참고", **change}
        opinion["citations"] = [citation]
        (tmp_path / f"{facts['case_id']}.json").write_text(json.dumps(opinion), encoding="utf-8")

        path = f"/api/transactions/{tx}/review-assist"
        posted = c.post(path)
        assert posted.status_code == 200
        body = posted.json()
        assert body["status"] == ("blocked" if error else "ready")
        assert body["validation"]["kb_version"] == "laws-" + hashlib.sha256(laws.read_bytes()).hexdigest()[:12]
        assert body["ai_assist"]["generator"]["kb_version"] == "laws-original"
        assert body["ai_assist"]["citations"] == ([] if error else [citation])
        if error:
            assert {"where": "citations[0]", "codes": [error]} in body["sentences"]
            assert next(iter(change.values())) not in posted.text
        assert c.get(path).json() == body

        c.post("/api/reviews", json={"tx_id": tx, "opinion": "investigate", "reason": "거래 확인"})
        report = c.post("/api/reports", json={"tx_id": tx})
        assert report.status_code == 201
        assert report.json()["validation"] == body["validation"]
        assert report.json()["citations"] == body["ai_assist"]["citations"]


@pytest.mark.parametrize("configured", [False, True])
def test_stored_requires_readable_laws_at_startup(serve_dir, tmp_path, monkeypatch, configured):
    monkeypatch.setenv("WHITEEYE_REVIEW_GENERATOR", "stored")
    monkeypatch.setenv("WHITEEYE_DATA_DIR", str(serve_dir))
    monkeypatch.setenv("WHITEEYE_DB_PATH", str(tmp_path / "reviews.sqlite"))
    monkeypatch.delenv("WHITEEYE_LAWS_PATH", raising=False)
    if configured:
        monkeypatch.setenv("WHITEEYE_LAWS_PATH", str(tmp_path / "missing.jsonl"))
    app = create_app(Settings.from_env(), bus=MemoryBus(), start_ticker=False, start_consumers=False)
    with pytest.raises(ValueError, match="WHITEEYE_LAWS_PATH"):
        with TestClient(app):
            pass


def test_stored_generator_without_file_is_503(serve_dir, tmp_path):
    laws, _ = _law_file(tmp_path)
    s = Settings(k=K, data_dir=serve_dir, db_path=tmp_path / "r.sqlite",
                 review_generator="stored", review_store=tmp_path / "opinions", laws_path=laws)
    app = create_app(s, bus=MemoryBus(), start_ticker=False, start_consumers=False)
    with TestClient(app) as c:
        tx = _first(c)
        assert c.post(f"/api/transactions/{tx}/review-assist").status_code == 503


def test_report_uses_validated_assist(client):
    tx = _first(client)
    client.post("/api/reviews", json={"tx_id": tx, "opinion": "investigate", "reason": "확인 필요"})
    assisted = client.post(f"/api/transactions/{tx}/review-assist").json()
    r = client.post("/api/reports", json={"tx_id": tx}).json()
    assert r["validation"] == assisted["validation"]
    narrative = r["sections"]["5_suspicion_basis"]["narrative"]
    assert assisted["ai_assist"]["facts"][0]["text"] in narrative
    assert r["sections"]["5_suspicion_basis"]["ai_recommendation"] == "recommend_investigation"
    gen = r["sections"]["5_suspicion_basis"]["ai_generator"]
    assert gen == {"mode": "template", "generated_at": assisted["generated_at"]}
    assert r["sections"]["5_suspicion_basis"]["reviewer_opinion"]["opinion"] == "investigate"



@pytest.mark.parametrize("failed", [False, True])
def test_review_assist_api_exposes_only_codes_for_hidden_sentences(client, tmp_path, failed):
    tx = _first(client)
    facts = client.get(f"/api/transactions/{tx}/case-facts").json()
    opinion = template_opinion(facts)
    valid_text = opinion["facts"][0]["text"]
    amount = "814,630,975.27"
    bad_text = f"거래 TX{tx}의 금액은 {amount} {facts['target']['payment_currency']}입니다."
    index = len(opinion["facts"])
    opinion["facts"].append({"text": bad_text, "refs": [f"tx:{tx}.amount_paid"]})
    if failed:
        opinion["ai_recommendation"] = "exclude"
    (tmp_path / f"{facts['case_id']}.json").write_text(json.dumps(opinion, ensure_ascii=False), encoding="utf-8")
    client.app.state.generator = StoredGenerator(tmp_path)

    path = f"/api/transactions/{tx}/review-assist"
    posted = client.post(path)
    assert posted.status_code == 200
    body = posted.json()
    stored = client.app.state.assists.latest(tx)
    where = f"facts[{index}]"
    internal = next(sentence for sentence in stored["sentences"] if sentence["where"] == where)
    assert internal["text"] == bad_text and internal["codes"]
    assert any(amount in issue["message"] for issue in stored["validation"]["issues"])
    assert body["status"] == ("failed" if failed else "blocked")
    assert next(sentence for sentence in body["sentences"] if sentence["where"] == where) == {
        "where": where, "codes": internal["codes"],
    }
    assert amount not in posted.text
    if failed:
        assert body["ai_assist"] is None
        assert all(set(sentence) == {"where", "codes"} for sentence in body["sentences"])
    else:
        assert body["sentences"][0]["text"] == valid_text
    assert client.get(path).json() == body

    client.post("/api/reviews", json={"tx_id": tx, "opinion": "investigate", "reason": "거래 확인"})
    report = client.post("/api/reports", json={"tx_id": tx})
    assert report.status_code == 201
    assert amount not in report.text
    if not failed:
        assert valid_text in report.json()["sections"]["5_suspicion_basis"]["narrative"]


def test_vendored_validator_matches_source_record():
    """검증기 사본을 BE에서 고치지 않았는지: SOURCE.md 해시와 같아야 한다(바꾸려면 AI 저장소에서 고치고 다시 받기)."""
    import hashlib
    import re
    from pathlib import Path
    d = Path(__file__).resolve().parents[1] / "whiteeye_be" / "vendor" / "review_validator"
    rows = dict(re.findall(r"\| `([\w.]+\.py)` \| `([0-9a-f]{64})` \|", (d / "SOURCE.md").read_text(encoding="utf-8")))
    assert rows and set(rows) == {p.name for p in d.glob("*.py")}
    for name, h in rows.items():
        assert hashlib.sha256((d / name).read_bytes()).hexdigest() == h, name
