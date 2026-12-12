"""CaseFacts — 공통 연동 명세 §2 (BE → RAG).

스키마 `tests/spec_schemas/`는 WhiteEye-DL.github.io `docs/common-spec` bbe03ca에서 복사했다.
`case_facts.schema.json`만 `view_bank` 칸이 든 `fix/case-facts-view-bank` 67265b3(github.io #8, 리뷰 중)으로 갱신했다.
"""
import json
from pathlib import Path

import pandas as pd
import pytest
from jsonschema import Draft202012Validator
from referencing import Registry, Resource

from whiteeye_be.case_facts import CRITERIA_VERSION, CaseFactsIndex
from whiteeye_be.config import Settings
from whiteeye_be.contracts import FORBIDDEN_COLUMNS
from whiteeye_be.related import NotVisible

from .conftest import DAYS, K

SCHEMAS = Path(__file__).parent / "spec_schemas"
S = Settings(k=K)
TX = "100"


def _validator() -> Draft202012Validator:
    docs = {p.name: json.loads(p.read_text(encoding="utf-8")) for p in SCHEMAS.glob("*.json")}
    registry = Registry().with_resources(
        (doc["$id"], Resource.from_contents(doc)) for doc in docs.values())
    return Draft202012Validator(docs["case_facts.schema.json"], registry=registry)


def _txns(rows) -> pd.DataFrame:
    out = []
    for tx, ts, s, r, amt, cur in rows:
        out.append({"tx_id": tx, "timestamp": pd.Timestamp(ts), "sender": s, "receiver": r,
                    "amount_paid": float(amt), "payment_currency": cur,
                    "amount_received": float(amt), "receiving_currency": cur,
                    "payment_format": "ACH", "amount_usd": float(amt)})
    return pd.DataFrame(out)


ROWS = [
    (TX, "2022-09-07 13:05", "1:A", "2:B", 1000, "US Dollar"),
    # ④ 이전 송금 (24시간 밖)
    ("50", "2022-09-05 10:00", "1:A", "3:P", 100, "US Dollar"),
    ("51", "2022-09-05 11:00", "1:A", "3:Q", 120, "US Dollar"),
    ("52", "2022-09-06 09:00", "1:A", "3:R", 80, "US Dollar"),
    # ① 24시간 안 송금
    ("60", "2022-09-07 08:00", "1:A", "4:C", 50, "US Dollar"),
    ("61", "2022-09-07 09:00", "1:A", "4:D", 60, "US Dollar"),
    # ② 입금, ③ 연쇄 70 ← 80 ← 81
    ("70", "2022-09-07 10:00", "5:E", "1:A", 600, "US Dollar"),
    ("80", "2022-09-07 07:00", "6:F", "5:E", 600, "US Dollar"),
    ("81", "2022-09-07 01:00", "7:G", "6:F", 600, "US Dollar"),
    # 기준 거래 뒤
    ("90", "2022-09-07 14:00", "2:B", "8:H", 900, "US Dollar"),
    ("91", "2022-09-07 20:00", "1:A", "8:I", 10, "US Dollar"),
]
SCORES = pd.DataFrame([{"tx_id": TX, "score": 3.2, "rank_in_day": 7, "model_run_id": "m1"}])


def _facts(rows=ROWS, as_of="2022-09-07 15:00"):
    return CaseFactsIndex(_txns(rows), SCORES, S).build(TX, pd.Timestamp(as_of))


def _keys(obj):
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield k
            yield from _keys(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _keys(v)


def _tx_ids(facts) -> set[str]:
    ids = {facts["target"]["tx_id"]} | {r["tx"]["tx_id"] for r in facts["related"]}
    return ids | {t for c in facts["criteria"] for t in c["evidence_tx_ids"]}


def test_case_facts_follow_common_schema():
    facts = _facts()
    errors = sorted(_validator().iter_errors(facts), key=str)
    assert not errors, errors
    assert not FORBIDDEN_COLUMNS & set(_keys(facts))
    assert facts["case_id"] == "C-20220907-100"
    assert facts["as_of"] == "2022-09-07T15:00:00"
    assert facts["tx_time"] == "2022-09-07T13:05:00"
    assert facts["target"]["amount_usd"] == 1000.0
    assert (facts["score"], facts["rank_in_day"], facts["model_run_id"]) == (3.2, 7, "m1")
    assert facts["criteria_version"] == CRITERIA_VERSION


def test_criteria_values_and_evidence():
    by_id = {c["id"]: c for c in _facts()["criteria"]}
    assert sorted(by_id) == [1, 2, 3, 4, 5]
    assert all(by_id[i]["met"] is True for i in (1, 2, 3, 4))
    assert by_id[5]["met"] is False                       # 받는 계좌 2:B로 들어온 송금은 이번 것뿐
    assert by_id[5]["values"] == {"n_senders_to_receiver": 1}
    assert by_id[1]["values"] == {"n_receivers": 3}
    assert by_id[1]["evidence_tx_ids"] == ["60", "61"]
    assert by_id[2]["values"] == {"recv_usd_24h": 600.0, "amount_usd": 1000.0, "recv_ratio": 0.6}
    assert by_id[2]["evidence_tx_ids"] == ["70"]
    assert by_id[3]["values"] == {"chain_depth": 3}
    assert by_id[3]["evidence_tx_ids"] == ["70", "80", "81"]
    assert by_id[4]["values"] == {"n_prior_sends": 5, "prior_median_usd": 80.0,
                                  "usd_to_median_ratio": 12.5}
    assert by_id[4]["evidence_tx_ids"] == []


def test_chain_evidence_added_to_related_and_after_target_marked():
    rel = {r["tx"]["tx_id"]: r for r in _facts()["related"]}
    assert rel["81"]["method"] == "criterion_chain"
    assert rel["81"]["hop"] == 3
    assert rel["81"]["after_target"] is False
    assert rel["70"]["method"] == "simple_direct"
    assert rel["70"]["direction"] == "in"
    assert rel["60"]["direction"] == "out"
    assert rel["80"]["method"] == "simple_hop"
    assert rel["90"]["after_target"] is True
    assert rel["90"]["direction"] == "out"


def test_aggregates_use_criteria_window_before_target():
    agg = _facts()["aggregates"]
    assert agg["sender_out_24h_count"] == 2
    assert agg["sender_out_24h_usd_sum"] == 110.0
    assert agg["sender_in_24h_count"] == 1
    assert agg["sender_in_24h_usd_sum"] == 600.0
    assert agg["receiver_in_24h_count"] == 0
    assert agg["receiver_in_24h_usd_sum"] == 0.0


def test_nothing_after_as_of():
    facts = _facts(as_of="2022-09-07 13:30")
    assert "90" not in _tx_ids(facts)
    assert "91" not in _tx_ids(facts)
    assert all(pd.Timestamp(r["tx"]["timestamp"]) <= pd.Timestamp("2022-09-07 13:30")
               for r in facts["related"])


def test_not_visible_or_not_scored():
    index = CaseFactsIndex(_txns(ROWS), SCORES, S)
    with pytest.raises(NotVisible):
        index.build(TX, pd.Timestamp("2022-09-07 13:00"))
    with pytest.raises(KeyError):
        index.build("60", pd.Timestamp("2022-09-07 15:00"))
    with pytest.raises(KeyError):
        index.build("999", pd.Timestamp("2022-09-07 15:00"))


def test_unknowns_name_missing_history():
    facts = _facts(rows=[r for r in ROWS if r[0] not in {"50", "51", "52", "60", "61"}])
    by_id = {c["id"]: c for c in facts["criteria"]}
    assert by_id[4]["met"] is None                        # 이전 송금 3건 미만 → 판단 불가
    assert by_id[4]["values"] == {"n_prior_sends": 0, "prior_median_usd": None,
                                  "usd_to_median_ratio": None}
    text = " ".join(facts["unknowns"])
    assert "이전 송금" in text
    assert "2022-09-07T01:00:00" in text  # 데이터가 24시간 창 중간에 시작
    assert "판단할 수 없음" in text


def test_met_matches_serving_criteria_and_stays_visible(served):
    index = CaseFactsIndex(served.txns, served.scores, S)
    for day in DAYS[1:]:
        cut = pd.Timestamp(day) + pd.Timedelta(days=1)
        scored = served.scores[served.scores["day"] == day]
        for tx, crit in zip(scored["tx_id"], scored["criteria"]):
            facts = index.build(tx, cut)
            met = [c["id"] for c in facts["criteria"] if c["met"]]
            assert met == [int(c) for c in (crit or "").split(";") if c], tx
            ts = served.txns.set_index("tx_id")["timestamp"]
            assert all(ts[t] <= cut for t in _tx_ids(facts)), tx


def test_evidence_is_capped_and_noted():
    """한 기준의 근거 거래가 상한보다 많으면 이번 거래에 가까운 것만 남기고 unknowns에 적는다(070 ① 최대 18,588건)."""
    from whiteeye_be.case_facts import EVIDENCE_LIMIT
    n = EVIDENCE_LIMIT + 7
    rows = [(TX, "2022-09-07 13:05", "1:A", "2:B", 1000, "US Dollar")]
    rows += [(str(1000 + i), f"2022-09-07 {i // 60 + 1:02d}:{i % 60:02d}", "1:A", f"9:R{i}", 10, "US Dollar")
             for i in range(n)]
    f = _facts(rows, as_of="2022-09-07 23:59")
    c1 = next(c for c in f["criteria"] if c["id"] == 1)
    assert c1["values"]["n_receivers"] == n + 1
    assert len(c1["evidence_tx_ids"]) == EVIDENCE_LIMIT
    assert c1["evidence_tx_ids"][-1] == str(1000 + n - 1)          # 가장 가까운 거래는 남음
    assert any(f"{n}건" in u and str(EVIDENCE_LIMIT) in u for u in f["unknowns"])
    assert not list(_validator().iter_errors(f))
