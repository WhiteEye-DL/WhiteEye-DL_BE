import pandas as pd

from whiteeye_be.close import close_day
from whiteeye_be.config import Settings
from whiteeye_be.contracts import QUEUE_COLUMNS
from whiteeye_be.related import RelatedIndex

from .conftest import K, RULES_PER_DAY

S = Settings(k=K)


def _close(served, day):
    return close_day(served, RelatedIndex(served.txns), day, S)


def test_confirmed_queue_is_model_top_k(served):
    c = _close(served, "2022-09-09")
    assert len(c.queue) == K
    assert c.queue["rank"].tolist() == list(range(1, K + 1))
    day = served.scores[served.scores["day"] == "2022-09-09"]
    expected = day.sort_values("rank_in_day")["tx_id"].head(K).tolist()
    assert c.queue["tx_id"].tolist() == expected


def test_rule_heavy_day(served):
    """통과 조건 ①: 규칙 경보가 K보다 많아도 목록은 K건, 넘친 규칙 경보는 하나도 안 빠짐."""
    c = _close(served, "2022-09-10")
    assert RULES_PER_DAY["2022-09-10"] > K
    assert len(c.queue) == K
    assert c.counts.n_rule_hits == RULES_PER_DAY["2022-09-10"]
    assert c.counts.n_rule_in_queue + c.counts.n_rule_outside == c.counts.n_rule_hits
    assert len(c.rule_outside) == c.counts.n_rule_outside >= RULES_PER_DAY["2022-09-10"] - K
    shown = set(c.queue.loc[c.queue["rule_ids"] != "", "tx_id"]) | set(c.rule_outside["tx_id"])
    hit = served.scores[(served.scores["day"] == "2022-09-10") & (served.scores["rule_ids"] != "")]
    assert shown == set(hit["tx_id"])


def test_build_matches_close_day(served):
    for day in ["2022-09-09", "2022-09-10"]:
        built = served.close_queue[served.close_queue["day"] == day][QUEUE_COLUMNS].reset_index(drop=True)
        fresh = _close(served, day).queue[QUEUE_COLUMNS].reset_index(drop=True)
        assert built.astype(str).equals(fresh.astype(str)), day


def test_planted_cycle_is_one_cluster(fake_inputs, served):
    checked = 0
    for day in ["2022-09-09", "2022-09-10"]:
        c = _close(served, day)
        cl = dict(zip(c.queue["tx_id"], c.queue["cluster_id"]))
        for cycle in fake_inputs.planted["cycle"]:
            if all(t in cl for t in cycle):
                assert len({cl[t] for t in cycle}) == 1, cycle
                checked += 1
    assert checked >= 1


def test_related_ids_respect_day_end(served):
    c = _close(served, "2022-09-09")
    end = pd.Timestamp("2022-09-10")
    ts = served.txns.set_index("tx_id")["timestamp"]
    for ids in c.queue["related_tx_ids"]:
        assert all(ts[i] < end for i in ids.split(";") if i)
