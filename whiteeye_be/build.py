"""입력(원본 · 점수 · 규칙) → 서빙 파일 5개.

python -m whiteeye_be.build --inputs data/fake_inputs --out data/serve
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd

from . import contracts as C
from .config import Settings
from .criteria import CriteriaIndex


def usd_rates(raw: pd.DataFrame) -> dict[str, float]:
    rates = {"US Dollar": 1.0}
    currencies = set(raw["payment_currency"]) | set(raw["receiving_currency"])
    for c in sorted(currencies - {"US Dollar"}):
        to_usd = raw[(raw["payment_currency"] == c) & (raw["receiving_currency"] == "US Dollar")]
        if len(to_usd):
            rates[c] = float((to_usd["amount_received"] / to_usd["amount_paid"]).median())
            continue
        from_usd = raw[(raw["payment_currency"] == "US Dollar") & (raw["receiving_currency"] == c)]
        if len(from_usd):
            rates[c] = float((from_usd["amount_paid"] / from_usd["amount_received"]).median())
            continue
        raise ValueError(f"USD 환산 근거 거래가 없는 통화: {c}")
    return rates


def _join_rules(rule_hits: pd.DataFrame) -> pd.Series:
    return (rule_hits.drop_duplicates(["tx_id", "rule_id"])
            .groupby("tx_id")["rule_id"].apply(lambda s: ";".join(sorted(set(s)))))


def _close_queue(txns, served, rule_hits, minutes, settings: Settings) -> pd.DataFrame:
    """재생일마다 하루 마감 확정 목록을 미리 계산한다(서버의 close_day와 같은 함수)."""
    from .close import close_day  # close → related → config 순환을 피하려고 여기서 읽는다
    from .related import RelatedIndex

    t = txns.assign(day=C.day_of(txns["timestamp"]))
    serving = C.Serving(txns=t, scores=served, rule_hits=rule_hits, close_queue=pd.DataFrame(),
                        minutes=minutes, model_cards=[])
    index = RelatedIndex(t)
    parts = [close_day(serving, index, d, settings).queue[C.QUEUE_COLUMNS]
             for d in sorted(served["day"].unique())]
    if not parts:
        return pd.DataFrame({c: pd.Series(dtype="int64" if c == "rank" else "object") for c in C.QUEUE_COLUMNS})
    return pd.concat(parts, ignore_index=True)


def build(raw: pd.DataFrame, scores: pd.DataFrame, rule_hits: pd.DataFrame, settings: Settings,
          out_dir: Path, model_cards=()) -> None:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    txns = raw[C.TXN_COLUMNS].copy()
    txns["tx_id"] = txns["tx_id"].astype(str)
    if "amount_usd" in raw:
        amount_usd = pd.to_numeric(raw["amount_usd"], errors="raise").astype(float)
        if not np.isfinite(amount_usd).all():
            raise ValueError("입력의 USD 환산 금액에 유한하지 않은 값이 있습니다.")
        txns["amount_usd"] = amount_usd
    else:
        rates = usd_rates(txns)
        txns["amount_usd"] = (txns["amount_paid"] * txns["payment_currency"].map(rates)).round(2)

    sc = scores[C.SCORE_IN_COLUMNS].copy()  # true_label 등 다른 열은 여기서 버린다
    sc["tx_id"] = sc["tx_id"].astype(str)
    rh = rule_hits[C.RULE_IN_COLUMNS].copy()
    rh["tx_id"] = rh["tx_id"].astype(str)
    rh = rh.drop_duplicates(["tx_id", "rule_id"]).sort_values(["tx_id", "rule_id"]).reset_index(drop=True)
    joined = _join_rules(rh)

    limit = settings.top_per_day_factor * settings.k
    keep = sc[(sc["rank_in_day"] <= limit) | sc["tx_id"].isin(joined.index)]
    served = txns.merge(keep, on="tx_id", how="inner")
    served["rule_ids"] = served["tx_id"].map(joined).fillna("")
    criteria = CriteriaIndex(txns)
    served["criteria"] = [";".join(map(str, criteria.for_tx(t))) for t in served["tx_id"]]
    served = served.sort_values(["day", "rank_in_day"], kind="mergesort")[C.SERVE_SCORE_COLUMNS]

    minutes = (txns.assign(minute=txns["timestamp"].dt.floor("min")).groupby("minute").size()
               .rename("n_transactions").reset_index())
    served = served.reset_index(drop=True)
    rh_served = rh[rh["tx_id"].isin(set(served["tx_id"]))].reset_index(drop=True)
    queue = _close_queue(txns, served, rh_served, minutes, settings)

    files = {
        C.TRANSACTIONS_FILE: txns[C.SERVE_TXN_COLUMNS],
        C.SCORES_FILE: served,
        C.RULE_HITS_FILE: rh_served,
        C.CLOSE_QUEUE_FILE: queue,
        C.MINUTES_FILE: minutes[C.MINUTE_COLUMNS],
    }
    for name, df in files.items():
        bad = C.FORBIDDEN_COLUMNS & set(df.columns)
        assert not bad, f"{name}에 금지된 열: {bad}"
        df.to_parquet(out_dir / name, index=False)
    for card in model_cards:
        card = {k: v for k, v in card.items() if k not in C.FORBIDDEN_COLUMNS}
        (out_dir / f"model_card_{card['model_run_id']}.json").write_text(
            json.dumps(card, ensure_ascii=False, indent=2), encoding="utf-8")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--inputs", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args()
    settings = Settings.from_env()
    cards = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(a.inputs.glob(C.MODEL_CARD_GLOB))]
    build(pd.read_parquet(a.inputs / "raw.parquet"), pd.read_parquet(a.inputs / "scores.parquet"),
          pd.read_parquet(a.inputs / "rule_hits.parquet"), settings, a.out, cards)
    print(f"wrote {a.out}")


if __name__ == "__main__":
    main()
