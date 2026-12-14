"""입력(원본 · 점수 · 규칙) → 서빙 파일 5개.

python -m whiteeye_be.build --inputs data/fake_inputs --out data/serve
python -m whiteeye_be.build --inputs data/inputs_070 --out data/serve_070 --view-bank 070   # 은행 시야 빌드

은행 시야 빌드(공통 명세 INTERFACE §7-1, 070 고정 은행): 원본 은행 문자열(`from_bank` · `to_bank`)로 그 은행이
관여한 거래만 **가장 먼저** 남긴다. 그래서 관련 거래 · 심사 기준 · CaseFacts · 마감 · 묶음이 모두 그 은행의 시야가 된다.
- USD 환율은 거르기 전 전체 거래로 정한다(070은 통화가 다른 거래가 없어 거른 뒤에는 환율 근거가 없다).
- 점수는 남은 거래만 두고 날짜마다 원래 순위 순서대로 1부터 다시 매긴다(전체 순위를 그대로 두면
  `rank_in_day ≤ 3K` 필터에 다 걸려 오류 없이 빈 목록이 된다).
"""
from __future__ import annotations

import argparse
import json
import re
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


def _check_view(raw: pd.DataFrame, view_bank) -> None:
    if not isinstance(view_bank, str) or not re.fullmatch(r"[0-9]+", view_bank):
        raise ValueError(f"view_bank는 원본 문자열 은행 ID여야 합니다(예 \"070\"): {view_bank!r}")
    missing = [c for c in C.BANK_COLUMNS if c not in raw]
    if missing:
        raise ValueError(f"은행 시야 빌드에는 원본 은행 문자열 열이 필요합니다: {missing}")
    for c in C.BANK_COLUMNS:
        if not raw[c].map(lambda v: isinstance(v, str)).all():
            raise ValueError(f"{c}는 원본 문자열이어야 합니다(정수로 바꾸면 012와 0012가 합쳐짐).")


def _check_cards(model_cards, view_bank: str | None) -> None:
    """카드에 적힌 시야와 빌드 시야가 다르면 멈춘다. `--view-bank`를 빠뜨리면 070 점수로 전체 시야 화면이 나온다.
    시야를 적지 않은 예전 카드는 비교할 값이 없어 넘어간다."""
    for card in model_cards:
        if "view_bank" in card and card["view_bank"] != view_bank:
            raise ValueError(f"모델 카드({card.get('model_run_id')})의 view_bank {card['view_bank']!r}와 "
                             f"빌드 시야 {view_bank!r}가 다릅니다. --view-bank를 확인하세요.")


def _rerank_in_view(sc: pd.DataFrame, visible: pd.Series) -> pd.DataFrame:
    """그 은행 거래의 점수만 남기고, 날짜마다 원래 순위 순서대로 1부터 다시 매긴다."""
    sc = sc[sc["tx_id"].isin(set(visible))].sort_values(["day", "rank_in_day"], kind="mergesort").copy()
    sc["rank_in_day"] = sc.groupby("day").cumcount() + 1
    return sc.reset_index(drop=True)


def build(raw: pd.DataFrame, scores: pd.DataFrame, rule_hits: pd.DataFrame, settings: Settings,
          out_dir: Path, model_cards=(), view_bank: str | None = None) -> None:
    out_dir = Path(out_dir)
    model_cards = list(model_cards)
    _check_cards(model_cards, view_bank)
    if view_bank is not None:
        _check_view(raw, view_bank)
    out_dir.mkdir(parents=True, exist_ok=True)
    txn_columns = C.TXN_COLUMNS + (C.BANK_COLUMNS if view_bank is not None else [])
    txns = raw[txn_columns].copy()
    txns["tx_id"] = txns["tx_id"].astype(str)
    if "amount_usd" in raw:
        amount_usd = pd.to_numeric(raw["amount_usd"], errors="raise").astype(float)
        if not np.isfinite(amount_usd).all():
            raise ValueError("입력의 USD 환산 금액에 유한하지 않은 값이 있습니다.")
        txns["amount_usd"] = amount_usd
    else:
        rates = usd_rates(txns)
        txns["amount_usd"] = (txns["amount_paid"] * txns["payment_currency"].map(rates)).round(2)
    if view_bank is not None:  # 환율을 정한 뒤에 거른다
        involved = (txns["from_bank"] == view_bank) | (txns["to_bank"] == view_bank)
        txns = txns[involved].reset_index(drop=True)

    sc = scores[C.SCORE_IN_COLUMNS].copy()  # true_label 등 다른 열은 여기서 버린다
    sc["tx_id"] = sc["tx_id"].astype(str)
    if view_bank is not None:
        sc = _rerank_in_view(sc, txns["tx_id"])
    rh = rule_hits[C.RULE_IN_COLUMNS].copy()
    rh["tx_id"] = rh["tx_id"].astype(str)
    rh = rh.drop_duplicates(["tx_id", "rule_id"]).sort_values(["tx_id", "rule_id"]).reset_index(drop=True)
    joined = _join_rules(rh)

    limit = settings.top_per_day_factor * settings.k
    keep = sc[(sc["rank_in_day"] <= limit) | sc["tx_id"].isin(joined.index)]
    served = txns.merge(keep, on="tx_id", how="inner")
    served["rule_ids"] = served["tx_id"].map(joined).fillna("")
    criteria = CriteriaIndex(txns, view_bank=view_bank)
    served["criteria"] = [";".join(map(str, criteria.for_tx(t))) for t in served["tx_id"]]
    served = served.sort_values(["day", "rank_in_day"], kind="mergesort")[C.SERVE_SCORE_COLUMNS]

    minutes = (txns.assign(minute=txns["timestamp"].dt.floor("min")).groupby("minute").size()
               .rename("n_transactions").reset_index())
    served = served.reset_index(drop=True)
    rh_served = rh[rh["tx_id"].isin(set(served["tx_id"]))].reset_index(drop=True)
    queue = _close_queue(txns, served, rh_served, minutes, settings)

    serve_txn_columns = C.SERVE_TXN_COLUMNS + (C.BANK_COLUMNS if view_bank is not None else [])
    files = {
        C.TRANSACTIONS_FILE: txns[serve_txn_columns],
        C.SCORES_FILE: served,
        C.RULE_HITS_FILE: rh_served,
        C.CLOSE_QUEUE_FILE: queue,
        C.MINUTES_FILE: minutes[C.MINUTE_COLUMNS],
    }
    for name, df in files.items():
        bad = C.FORBIDDEN_COLUMNS & set(df.columns)
        assert not bad, f"{name}에 금지된 열: {bad}"
        df.to_parquet(out_dir / name, index=False)
    (out_dir / C.VIEW_FILE).write_text(json.dumps({"view_bank": view_bank}), encoding="utf-8")
    for card in model_cards:
        card = {k: v for k, v in card.items() if k not in C.FORBIDDEN_COLUMNS}
        (out_dir / f"model_card_{card['model_run_id']}.json").write_text(
            json.dumps(card, ensure_ascii=False, indent=2), encoding="utf-8")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--inputs", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--view-bank", default=None, help='은행 시야 빌드. 원본 문자열 은행 ID(예 "070")')
    a = ap.parse_args()
    settings = Settings.from_env()
    cards = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(a.inputs.glob(C.MODEL_CARD_GLOB))]
    build(pd.read_parquet(a.inputs / "raw.parquet"), pd.read_parquet(a.inputs / "scores.parquet"),
          pd.read_parquet(a.inputs / "rule_hits.parquet"), settings, a.out, cards, view_bank=a.view_bank)
    print(f"wrote {a.out}" + (f" (view_bank={a.view_bank})" if a.view_bank else ""))


if __name__ == "__main__":
    main()
