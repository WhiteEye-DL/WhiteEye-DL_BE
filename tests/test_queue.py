import pandas as pd

from whiteeye_be.queue import QueueCounts, counts, ranked, rule_outside, top_k

DAY = "2022-09-09"


def frame(rows):
    """rows: (tx_id, "HH:MM", score, rank_in_day, rule_ids)"""
    df = pd.DataFrame(rows, columns=["tx_id", "hhmm", "score", "rank_in_day", "rule_ids"])
    df["timestamp"] = pd.to_datetime(DAY + " " + df.pop("hhmm"))
    df["day"] = DAY
    return df


END = pd.Timestamp(DAY) + pd.Timedelta(days=1) - pd.Timedelta(microseconds=1)


def test_queue_is_top_k_by_score():
    df = frame([("a", "01:00", 0.9, 1, ""), ("b", "02:00", 0.5, 3, ""),
                ("c", "03:00", 0.8, 2, ""), ("d", "04:00", 0.1, 4, "")])
    q = top_k(df, DAY, END, 2)
    assert q["tx_id"].tolist() == ["a", "c"]
    assert q["rank"].tolist() == [1, 2]


def test_rules_do_not_take_slots():
    df = frame([("a", "01:00", 0.9, 1, ""), ("b", "02:00", 0.8, 2, ""), ("r", "03:00", 0.1, 3, "R-01")])
    assert "r" not in top_k(df, DAY, END, 2)["tx_id"].tolist()
    assert rule_outside(df, DAY, END, 2)["tx_id"].tolist() == ["r"]


def test_rule_in_queue_counted():
    df = frame([("a", "01:00", 0.9, 1, "R-01"), ("b", "02:00", 0.8, 2, "R-02;R-04"),
                ("c", "03:00", 0.7, 3, ""), ("d", "04:00", 0.1, 4, "R-03")])
    assert counts(df, DAY, END, 3) == QueueCounts(n_rule_hits=3, n_rule_in_queue=2, n_rule_outside=1)


def test_provisional_only_until_t():
    df = frame([("a", "01:00", 0.9, 1, ""), ("late", "13:00", 0.99, 2, "R-01")])
    cut = pd.Timestamp(DAY + " 12:00")
    assert "late" not in top_k(df, DAY, cut, 5)["tx_id"].tolist()
    assert "late" not in rule_outside(df, DAY, cut, 0)["tx_id"].tolist()


def test_provisional_rank_changes_as_txns_arrive():
    df = frame([("a", "08:00", 0.5, 2, ""), ("b", "10:00", 0.9, 1, "")])
    at9 = ranked(df, DAY, pd.Timestamp(DAY + " 09:00"))
    at11 = ranked(df, DAY, pd.Timestamp(DAY + " 11:00"))
    assert at9.set_index("tx_id").loc["a", "rank"] == 1
    assert at11.set_index("tx_id").loc["a", "rank"] == 2


def test_ties_cut_by_rank_in_day():
    df = frame([("t3", "01:00", 0.9, 3, ""), ("t1", "02:00", 0.9, 1, ""), ("t2", "03:00", 0.9, 2, "")])
    assert top_k(df, DAY, END, 2)["tx_id"].tolist() == ["t1", "t2"]


def test_empty_day_returns_empty():
    df = frame([("a", "01:00", 0.9, 1, "R-01")])
    other = "2022-09-10"
    end = pd.Timestamp(other) + pd.Timedelta(days=1)
    assert len(top_k(df, other, end, 5)) == 0
    assert len(rule_outside(df, other, end, 5)) == 0
    assert counts(df, other, end, 5) == QueueCounts(0, 0, 0)
