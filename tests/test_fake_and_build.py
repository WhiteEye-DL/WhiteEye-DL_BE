import pandas as pd
import pyarrow.parquet as pq

from whiteeye_be.build import build, usd_rates
from whiteeye_be.config import Settings
from whiteeye_be.contracts import SERVING_FILES, load_serving
from whiteeye_be.criteria import criteria_for
from whiteeye_be.fake_data import make_fake

from .conftest import DAYS, K, RULES_PER_DAY


def test_fake_is_deterministic():
    a = make_fake(seed=7, days=DAYS, n_background=500, rule_alerts_per_day=RULES_PER_DAY)
    b = make_fake(seed=7, days=DAYS, n_background=500, rule_alerts_per_day=RULES_PER_DAY)
    assert a.raw.equals(b.raw)
    assert a.scores.equals(b.scores)


def test_fake_rule_alert_counts(fake_inputs):
    hits = fake_inputs.rule_hits.merge(fake_inputs.raw[["tx_id", "timestamp"]], on="tx_id")
    hits["day"] = hits["timestamp"].dt.strftime("%Y-%m-%d")
    per_day = hits.groupby("day")["tx_id"].nunique().to_dict()
    assert per_day == RULES_PER_DAY


def test_serving_has_no_true_label(fake_inputs, serve_dir):
    assert "true_label" in fake_inputs.scores.columns  # 입력에는 있다
    for name in SERVING_FILES:
        cols = pq.read_schema(serve_dir / name).names
        assert "true_label" not in cols and "split" not in cols, name


def test_score_file_rows(fake_inputs, served):
    alert_ids = set(fake_inputs.rule_hits["tx_id"])
    assert alert_ids <= set(served.scores["tx_id"])
    deep = served.scores[served.scores["rank_in_day"] > 3 * K]
    assert (deep["rule_ids"] != "").all()
    assert len(served.scores[served.scores["rank_in_day"] <= 3 * K]) == 3 * K * len(RULES_PER_DAY)


def test_rule_ids_joined(fake_inputs, tmp_path):
    raw, scores = fake_inputs.raw, fake_inputs.scores
    tx = scores.loc[scores["rank_in_day"] == 1, "tx_id"].iloc[0]
    hits = pd.DataFrame({"tx_id": [tx, tx, tx], "rule_id": ["R-04", "R-01", "R-01"],
                         "reason_text": ["a", "b", "b"]})
    s = Settings(k=K, data_dir=tmp_path, db_path=tmp_path / "r.sqlite")
    build(raw, scores, hits, s, tmp_path)
    got = load_serving(tmp_path).scores.set_index("tx_id").loc[tx, "rule_ids"]
    assert got == "R-01;R-04"


def test_usd_rates(fake_inputs):
    rates = usd_rates(fake_inputs.raw)
    assert rates["US Dollar"] == 1.0
    currencies = set(fake_inputs.raw["payment_currency"]) | set(fake_inputs.raw["receiving_currency"])
    assert currencies <= set(rates)


def test_criteria_backward_only(fake_inputs):
    raw = fake_inputs.raw
    last = fake_inputs.planted["fan_out"][0][-1]
    assert 1 in criteria_for(raw, last)
    row = raw[raw["tx_id"] == last].iloc[0]
    later = row.copy()
    later["tx_id"] = "LATER1"
    later["timestamp"] = row["timestamp"] + pd.Timedelta(hours=1)
    later["receiver"] = "NEW_RECEIVER"
    more = pd.concat([raw, later.to_frame().T.astype(raw.dtypes.to_dict())], ignore_index=True)
    assert criteria_for(more, last) == criteria_for(raw, last)


def test_minute_counts_sum(fake_inputs, served):
    replay = DAYS[1:]
    raw_days = fake_inputs.raw["timestamp"].dt.strftime("%Y-%m-%d")
    expected = int(raw_days.isin(replay).sum())
    got = int(served.minutes.loc[served.minutes["day"].isin(replay), "n_transactions"].sum())
    assert got == expected
