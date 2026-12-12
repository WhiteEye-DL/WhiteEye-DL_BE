import json

import pandas as pd
import pytest

from whiteeye_be import contracts as C
from whiteeye_be.build import build
from whiteeye_be.config import Settings
from whiteeye_be.prepare_model_sample import prepare_model_sample

DAY = "2022-09-07"
MODEL = "lgbm_relhist_s42"


@pytest.fixture
def legacy_sample(tmp_path):
    source = tmp_path / "sample"
    source.mkdir()
    raw = pd.DataFrame({
        "tx_id": [10, 20],
        "event_time": [f"{DAY} 09:10:00", f"{DAY} 09:11:00"],
        "from_bank_id": [5, 6], "from_account": ["00A", "00A"],
        "to_bank_id": [6, 5], "to_account": ["00A", "00A"],
        "amount_paid": [100, 120], "payment_currency": ["Euro", "Euro"],
        "amount_received": [100, 120], "receiving_currency": ["Euro", "Euro"],
        "payment_format": ["ACH", "ACH"], "amount_usd_est": [106.719, 128.0628],
        "true_label": [0, 1], "split": ["val", "val"],
    })
    scores = pd.DataFrame({
        "tx_id": [10, 20], "day": [DAY, DAY], "model_run_id": [MODEL, MODEL],
        "score_raw": [-0.5, 1.1], "score_prob": [0.3, 0.7], "rank_in_day": [2, 1],
        "pattern_id": [0, 5],
    })
    rules = pd.DataFrame({
        "tx_id": [10], "rule_id": ["R-07"], "reason_text": ["예시 모의 규칙"],
    })
    raw.to_parquet(source / "transactions.parquet", index=False)
    scores.to_parquet(source / "scores.parquet", index=False)
    rules.to_parquet(source / "rule_hits.parquet", index=False)
    card = {"model_run_id": MODEL, "model_name": "lgbm", "data_version": "test", "code_commit": "abc1234",
            "val_metrics": {"headline": {"AP": 0.3}}, "split_days": {"train": [0, 5], "val": [6, 7]},
            "note": "무튜닝 기준 모델 — 최종 모델 아님"}
    (source / "model_card.json").write_text(json.dumps(card), encoding="utf-8")
    return source


def test_sample_preserves_model_ranks_and_amounts_in_serving(legacy_sample, tmp_path):
    inputs = tmp_path / "inputs"
    prepare_model_sample(legacy_sample, inputs)
    raw = pd.read_parquet(inputs / "raw.parquet")
    scores = pd.read_parquet(inputs / "scores.parquet")
    rules = pd.read_parquet(inputs / "rule_hits.parquet")
    [card_path] = inputs.glob(C.MODEL_CARD_GLOB)
    card = json.loads(card_path.read_text(encoding="utf-8"))
    assert raw.columns.tolist() == C.SERVE_TXN_COLUMNS
    assert scores.columns.tolist() == C.SCORE_IN_COLUMNS
    assert raw["sender"].tolist() == ["5:00A", "6:00A"]
    assert raw["receiver"].tolist() == ["6:00A", "5:00A"]
    assert card["commit"] == "abc1234"
    assert card["val_metrics"] == {"AP": 0.3}
    assert "split_days" not in card
    # 예비 모델이라는 정보는 남긴다 (#20 리뷰): 학습 구간 날짜 · 원본 note
    assert card["train_period"] == "2022-09-01~2022-09-06"
    assert card["note"] == "무튜닝 기준 모델 — 최종 모델 아님"
    served = tmp_path / "serve"
    build(raw, scores, rules, Settings(k=1), served, [card])
    result = C.load_serving(served)
    assert list(result.close_queue["tx_id"]) == ["20"]
    assert list(result.scores["score"]) == [1.1, -0.5]
    assert result.txns.set_index("tx_id").loc["10", "amount_usd"] == 106.719
    assert list(result.rule_hits["rule_id"]) == ["R-07"]
    assert not (C.FORBIDDEN_COLUMNS & set(result.scores.columns))


def test_sample_rejects_score_for_unknown_transaction(legacy_sample, tmp_path):
    path = legacy_sample / "scores.parquet"
    scores = pd.read_parquet(path)
    scores.loc[1, "tx_id"] = 99
    scores.to_parquet(path, index=False)
    target = tmp_path / "inputs"
    with pytest.raises(ValueError, match="매칭되지 않는"):
        prepare_model_sample(legacy_sample, target)
    assert not target.exists()


def test_sample_rejects_score_with_wrong_day(legacy_sample, tmp_path):
    path = legacy_sample / "scores.parquet"
    scores = pd.read_parquet(path)
    scores.loc[1, "day"] = "2022-09-08"
    scores.to_parquet(path, index=False)
    with pytest.raises(ValueError, match="날짜가 일치하지 않습니다"):
        prepare_model_sample(legacy_sample, tmp_path / "inputs")


def test_sample_keeps_original_bank_strings_for_bank_build(legacy_sample, tmp_path):
    """새 은행 시야 입력은 원본 은행 문자열 from_bank · to_bank를 함께 준다(DATA_SPEC §9-6). 정수로 바꾸지 않고 그대로 넘긴다."""
    raw = pd.read_parquet(legacy_sample / "transactions.parquet")
    raw["from_bank"], raw["to_bank"] = ["0012", "012"], ["012", "0012"]
    raw.to_parquet(legacy_sample / "transactions.parquet", index=False)
    prepare_model_sample(legacy_sample, tmp_path / "inputs")
    out = pd.read_parquet(tmp_path / "inputs" / "raw.parquet")
    assert out["from_bank"].tolist() == ["0012", "012"] and out["to_bank"].tolist() == ["012", "0012"]
