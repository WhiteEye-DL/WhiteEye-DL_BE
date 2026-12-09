import pandas as pd
import pytest

from whiteeye_be.config import Settings
from whiteeye_be.queue import top_k
from whiteeye_be.related import NotVisible, RelatedIndex, clusters, hub_accounts, relation_label

from .conftest import DAYS, K

S = Settings(k=K)
D = "2022-09-09"


def frame(rows):
    """rows: (tx_id, "YYYY-MM-DD HH:MM" 또는 "HH:MM", sender, receiver, amount_usd)"""
    out = []
    for tx, ts, s, r, amt in rows:
        ts = ts if len(ts) > 5 else f"{D} {ts}"
        out.append({"tx_id": tx, "timestamp": pd.Timestamp(ts), "sender": s, "receiver": r, "amount_usd": float(amt)})
    return pd.DataFrame(out)


def ids(rel):
    return [i.tx_id for i in rel.items]


def test_related_never_after_cut(served):
    idx = RelatedIndex(served.txns)
    for day in DAYS[1:]:
        end = pd.Timestamp(day) + pd.Timedelta(days=1) - pd.Timedelta(microseconds=1)
        q = top_k(served.scores, day, end, K)
        ts_of = served.txns.set_index("tx_id")["timestamp"]
        for tx, t0 in zip(q["tx_id"], q["timestamp"]):
            for h in range(0, 7):
                cut = t0 + pd.Timedelta(hours=h)
                rel = idx.related(tx, cut, S)
                assert all(ts_of[i] <= cut for i in ids(rel)), (tx, cut)
                assert rel.visible_until == cut


def test_cut_before_top_m():
    rows = [("A", "12:00", "a", "b", 100)]
    rows += [(f"big{i}", f"12:{10 + i:02d}" if i < 40 else "12:59", "b", f"x{i}", 10_000) for i in range(40)]
    rows += [(f"small{i}", f"11:{10 + i:02d}", f"y{i}", "a", 1) for i in range(5)]
    rel = RelatedIndex(frame(rows)).related("A", pd.Timestamp(f"{D} 12:00"), S)
    assert sorted(ids(rel)) == sorted(f"small{i}" for i in range(5))
    assert rel.n_more == 0


def test_window_24h():
    rows = [("A", "2022-09-10 12:00", "a", "b", 100),
            ("old", "2022-09-09 11:00", "c", "a", 5),   # 25시간 전
            ("near", "2022-09-09 13:00", "d", "a", 5)]  # 23시간 전
    rel = RelatedIndex(frame(rows)).related("A", pd.Timestamp("2022-09-11 00:00"), S)
    assert ids(rel) == ["near"]


def test_two_hops_not_three():
    rows = [("AB", "10:00", "A", "B", 9), ("BC", "11:00", "B", "C", 9),
            ("CD", "12:00", "C", "D", 9), ("DE", "13:00", "D", "E", 9)]
    rel = RelatedIndex(frame(rows)).related("AB", pd.Timestamp(f"{D} 23:00"), S)
    got = {i.tx_id: (i.hop, i.method) for i in rel.items}
    assert got == {"BC": (1, "simple_direct"), "CD": (2, "simple_hop")}
    assert [i.rank for i in rel.items] == [1, 2]


def test_relation_labels():
    anchor = pd.Series({"sender": "a", "receiver": "b"})
    row = lambda s, r: pd.Series({"sender": s, "receiver": r})
    assert relation_label(anchor, row("x", "a"), 1) == "보낸 계좌로 들어온 돈"
    assert relation_label(anchor, row("a", "x"), 1) == "보낸 계좌가 보낸 다른 돈"
    assert relation_label(anchor, row("b", "x"), 1) == "받은 계좌가 다시 보낸 돈"
    assert relation_label(anchor, row("x", "b"), 1) == "받은 계좌로 들어온 다른 돈"
    assert relation_label(anchor, row("x", "y"), 2) == "2단계 연결"


def test_not_visible_raises():
    idx = RelatedIndex(frame([("A", "12:00", "a", "b", 1)]))
    with pytest.raises(NotVisible):
        idx.related("A", pd.Timestamp(f"{D} 11:59"), S)
    with pytest.raises(KeyError):
        idx.related("nope", pd.Timestamp(f"{D} 23:00"), S)


def test_hub_does_not_merge_clusters():
    tx = frame([("X", "10:00", "a", "h", 1), ("Y", "11:00", "b", "h", 1)])
    assert len(set(clusters(["X", "Y"], {}, tx, frozenset({"h"})).values())) == 2
    assert len(set(clusters(["X", "Y"], {}, tx, frozenset()).values())) == 1


def test_cluster_numbering_follows_rank():
    tx = frame([("P", "10:00", "a", "b", 1), ("Q", "11:00", "c", "d", 1), ("R", "12:00", "b", "e", 1)])
    got = clusters(["Q", "P", "R"], {}, tx, frozenset())
    assert got == {"Q": "G1", "P": "G2", "R": "G2"}


def test_hub_accounts_top_pct():
    rows = [(f"t{i}", "10:00", "hub", f"x{i}", 1) for i in range(50)] + [("u", "11:00", "p", "q", 1)]
    tx = frame(rows)
    tx["day"] = D
    assert hub_accounts(tx, D, 0.02) == frozenset({"hub"})  # 계좌 53개 × 0.02 → 1개
    assert hub_accounts(tx, D, 0.001) == frozenset()
