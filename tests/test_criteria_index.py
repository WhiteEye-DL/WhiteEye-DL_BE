"""심사 기준 ①~⑤와 경계 조건(이재혁 동의 2026-12-10).

- 24시간 창은 [t − 24h, t가 든 분의 시작) — 같은 분 거래는 앞뒤를 알 수 없어 뺀다(미래 정보 차단)
- ② 입금 후 송금은 USD 환산값(amount_usd)으로 비교
- ④ 금액 급증은 이전 송금이 3건 미만이면 판단 불가(met=None)
- ⑤ 여러 계좌에서 모임: 받는 계좌로 24시간 안에 서로 다른 3곳 이상이 송금(이번 보내는 계좌 포함)
"""
import pandas as pd

from whiteeye_be.criteria import CriteriaIndex, criteria_for


def _transactions(rows):
    frame = pd.DataFrame(
        rows, columns=["tx_id", "timestamp", "sender", "receiver", "amount_paid", "amount_received"],
    )
    frame["timestamp"] = pd.to_datetime(frame["timestamp"])
    frame["amount_usd"] = frame["amount_paid"].astype(float)
    return frame


def _explain(txns, tx_id):
    return {c["id"]: c for c in CriteriaIndex(txns).explain(tx_id)}


def test_window_excludes_same_minute_and_keeps_24h_start():
    txns = _transactions([
        ("10", "2022-09-07 12:00:30", "A", "Z", 80, 80),
        ("11", "2022-09-07 12:00:01", "B", "A", 500, 500),      # 같은 분 입금 — 뺌
        ("14", "2022-09-07 12:00:00", "A", "C", 650, 650),      # 같은 분 송금 — 뺌
        ("12", "2022-09-06 12:00:30", "A", "B", 10, 10),        # 창 시작(t − 24h) — 포함
        ("16", "2022-09-06 12:00:30", "X", "A", 40, 40),        # 창 시작 입금 — 포함
        ("17", "2022-09-06 12:00:29", "past", "A", 500, 500),   # 창 밖
        ("18", "2022-09-07 11:59:00", "A", "D", 5, 5),
    ])
    by_id = _explain(txns, "10")
    assert by_id[1]["values"] == {"n_receivers": 3}            # Z · B · D (C는 같은 분)
    assert by_id[1]["met"] is True
    assert by_id[2]["values"]["recv_usd_24h"] == 40.0          # 11(같은 분) · 17(창 밖) 제외
    assert by_id[2]["met"] is True                             # 40 ≥ 0.5 × 80


def test_received_amount_compared_in_usd():
    txns = _transactions([
        ("1", "2022-09-07 12:00", "A", "Z", 100, 100),
        ("2", "2022-09-07 10:00", "B", "A", 1000, 1000),
    ])
    txns.loc[txns["tx_id"] == "2", "amount_usd"] = 10.0         # 원래 통화로는 크지만 USD로는 10
    by_id = _explain(txns, "1")
    assert by_id[2]["values"] == {"recv_usd_24h": 10.0, "amount_usd": 100.0, "recv_ratio": 0.1}
    assert by_id[2]["met"] is False


def test_surge_needs_three_prior_sends():
    base = [("1", "2022-09-07 12:00", "A", "Z", 1000, 1000),
            ("2", "2022-09-01 10:00", "A", "P", 10, 10),
            ("3", "2022-09-02 10:00", "A", "Q", 10, 10)]
    two = _explain(_transactions(base), "1")[4]
    assert two["met"] is None                                  # 판단 불가
    assert two["values"]["n_prior_sends"] == 2
    three = _transactions(base + [("4", "2022-09-03 10:00", "A", "R", 10, 10)])
    assert _explain(three, "1")[4]["met"] is True
    assert CriteriaIndex(three).for_tx("1") == [4]
    assert 4 not in CriteriaIndex(_transactions(base)).for_tx("1")


def test_fan_in_counts_distinct_senders_including_this_one():
    txns = _transactions([
        ("1", "2022-09-07 12:00", "A", "R", 100, 100),
        ("2", "2022-09-07 09:00", "B", "R", 5, 5),
        ("3", "2022-09-07 10:00", "B", "R", 5, 5),              # 같은 계좌 두 번 — 한 곳
        ("4", "2022-09-07 12:00", "C", "R", 5, 5),              # 같은 분 — 뺌
    ])
    five = _explain(txns, "1")[5]
    assert five["values"] == {"n_senders_to_receiver": 2}
    assert five["met"] is False
    more = pd.concat([txns, _transactions([("5", "2022-09-07 11:00", "D", "R", 5, 5)])])
    five = _explain(more, "1")[5]
    assert (five["values"]["n_senders_to_receiver"], five["met"]) == (3, True)
    ix = CriteriaIndex(more)
    assert [ix.tx_id_at(r) for r in five["evidence_rows"]] == ["2", "3", "5"]   # 근거: 받는 계좌의 입금
    assert ix.for_tx("1") == [5]
    assert criteria_for(more, "1") == [5]


def test_chain_requires_three_strictly_earlier_non_self_transfers():
    txns = _transactions([
        ("1", "2022-09-07 12:00:00", "A", "Z", 100, 100),
        ("2", "2022-09-07 11:30:00", "B", "A", 1, 1),
        ("3", "2022-09-07 10:00:00", "C", "B", 1, 1),
        ("4", "2022-09-06 12:00:00", "D", "C", 1, 1),
        ("5", "2022-09-07 10:00:00", "X", "C", 1, 1),
        ("6", "2022-09-07 09:00:00", "C", "C", 1, 1),
    ])
    assert CriteriaIndex(txns).for_tx("1") == [3]
    assert CriteriaIndex(txns.loc[txns["tx_id"] != "4"]).for_tx("1") == []


def test_chain_ignores_same_minute_hop():
    txns = _transactions([
        ("1", "2022-09-07 12:00:40", "A", "Z", 100, 100),
        ("2", "2022-09-07 12:00:10", "B", "A", 1, 1),           # 같은 분 — 근거로 안 씀
        ("3", "2022-09-07 10:00:00", "C", "B", 1, 1),
        ("4", "2022-09-07 09:00:00", "D", "C", 1, 1),
    ])
    assert 3 not in CriteriaIndex(txns).for_tx("1")


def test_self_transfers_do_not_count_as_previous_sends_or_receipts():
    txns = _transactions([
        ("1", "2022-09-07 12:00", "A", "C", 90, 90),
        ("2", "2022-09-07 09:00", "A", "A", 60, 60),
        ("3", "2022-09-07 10:00", "A", "B", 10, 10),
        ("4", "2022-09-07 11:00", "A", "B", 10, 10),
    ])
    index = CriteriaIndex(txns)
    explained = {item["id"]: item for item in index.explain("1")}
    assert explained[1]["values"]["n_receivers"] == 2
    assert explained[2]["values"]["recv_usd_24h"] == 0
    assert explained[4]["values"]["n_prior_sends"] == 2
    assert explained[4]["met"] is None
    assert index.for_tx("1") == [item["id"] for item in explained.values() if item["met"]] == []


def test_self_transfer_anchor_adds_no_counterparty():
    txns = _transactions([
        ("1", "2022-09-07 12:00", "A", "A", 100, 100),
        ("2", "2022-09-07 09:00", "B", "A", 5, 5),
        ("3", "2022-09-07 10:00", "C", "A", 5, 5),
        ("4", "2022-09-07 08:00", "A", "B", 30, 30),
        ("5", "2022-09-07 08:30", "A", "C", 30, 30),
    ])
    index = CriteriaIndex(txns)
    explained = {item["id"]: item for item in index.explain("1")}
    assert explained[1]["values"]["n_receivers"] == 2
    assert explained[5]["values"]["n_senders_to_receiver"] == 2
    assert index.for_tx("1") == [item["id"] for item in explained.values() if item["met"]] == []


def test_surge_compares_valid_usd_amounts_and_handles_missing_conversion():
    txns = _transactions([
        ("1", "2022-09-07 12:00", "A", "Z", 100, 100),
        ("2", "2022-09-01 10:00", "A", "P", 1000, 1000),
        ("3", "2022-09-02 10:00", "A", "Q", 1000, 1000),
        ("4", "2022-09-03 10:00", "A", "R", 1000, 1000),
        ("5", "2022-09-04 10:00", "A", "R", 1000, 1000),
    ])
    txns["amount_usd"] = [100, 10, 10, 10, float("inf")]
    expected = {"n_prior_sends": 3, "prior_median_usd": 10.0, "usd_to_median_ratio": 10.0}
    index = CriteriaIndex(txns)
    assert _explain(txns, "1")[4]["values"] == expected
    assert 4 in index.for_tx("1") and _explain(txns, "1")[4]["met"] is True

    txns.loc[0, "amount_usd"] = float("nan")
    assert _explain(txns, "1")[4]["met"] is None
    assert _explain(txns, "1")[4]["values"]["usd_to_median_ratio"] is None
    assert 4 not in CriteriaIndex(txns).for_tx("1")

    txns.loc[0, "amount_usd"] = 100
    txns.loc[3, "amount_usd"] = float("nan")
    assert _explain(txns, "1")[4]["values"]["n_prior_sends"] == 2
    assert _explain(txns, "1")[4]["met"] is None


def test_chain_excludes_same_minute_between_prior_hops():
    txns = _transactions([
        ("1", "2022-09-07 12:00:00", "A", "Z", 100, 100),
        ("2", "2022-09-07 11:00:40", "B", "A", 1, 1),
        ("3", "2022-09-07 11:00:20", "C", "B", 1, 1),
        ("4", "2022-09-07 10:00:00", "D", "C", 1, 1),
    ])
    index = CriteriaIndex(txns)
    assert 3 not in index.for_tx("1")
    assert _explain(txns, "1")[3]["evidence_rows"] == []
