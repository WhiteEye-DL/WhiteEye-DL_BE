import pandas as pd

from whiteeye_be.criteria import CriteriaIndex, criteria_for


def _transactions(rows):
    frame = pd.DataFrame(
        rows, columns=["tx_id", "timestamp", "sender", "receiver", "amount_paid", "amount_received"],
    )
    frame["timestamp"] = pd.to_datetime(frame["timestamp"])
    return frame


def test_criteria_index_preserves_time_windows_and_original_order():
    txns = _transactions([
        ("10", "2022-09-07 12:00:00", "A", "Z", 80, 80),
        ("11", "2022-09-07 12:00:01", "future", "A", 500, 500),
        ("12", "2022-09-06 12:00:00", "A", "B", 10, 10),
        ("13", "2022-09-06 11:00:00", "A", "older", 21, 21),
        ("14", "2022-09-07 12:00:00", "A", "C", 650, 650),
        ("15", "2022-09-07 12:00:00", "Y", "A", 1, 1),
        ("16", "2022-09-06 12:00:00", "X", "A", 39, 39),
        ("17", "2022-09-06 11:59:59", "past", "A", 500, 500),
    ])
    assert CriteriaIndex(txns).for_tx("10") == [1, 2, 4]
    assert criteria_for(txns, "10") == [1, 2, 4]

    without_boundary = txns.loc[txns["tx_id"] != "16"]
    assert CriteriaIndex(without_boundary).for_tx("10") == [1, 4]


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
