"""팀 공통 패키지의 9/7 모델 샘플을 기존 서빙 빌드 입력으로 변환한다."""
from __future__ import annotations

import argparse
import json
import re
import tempfile
from pathlib import Path

import numpy as np
import pandas as pd

from . import contracts as C


def _validate_ids(frame: pd.DataFrame, name: str) -> None:
    ids = frame["tx_id"].astype(str)
    if not ids.str.fullmatch(r"0|[1-9][0-9]*").fillna(False).all():
        raise ValueError(f"{name}에 유효하지 않은 거래 ID가 있습니다.")
    frame["tx_id"] = ids


DATA_START = pd.Timestamp("2022-09-01")  # 공통 데이터 day 0 (DATA_SPEC)


def _train_period(card: dict) -> str | None:
    """원본 카드에 train_period가 없으면 split_days["train"](day 번호, 양 끝 포함)을 날짜로 바꾼다.
    split_days 자체는 서비스 파일에 넣지 않는다."""
    if card.get("train_period"):
        return card["train_period"]
    train = (card.get("split_days") or {}).get("train")
    if not train or len(train) != 2:
        return None
    a, b = (DATA_START + pd.Timedelta(days=int(d)) for d in train)
    return f"{a:%Y-%m-%d}~{b:%Y-%m-%d}"


def prepare_model_sample(source: Path, out: Path) -> None:
    raw = pd.read_parquet(source / "transactions.parquet")
    raw["timestamp"] = pd.to_datetime(raw["event_time"], errors="raise")
    if raw["timestamp"].isna().any() or raw["timestamp"].dt.tz is not None:
        raise ValueError("거래 시각은 시간대가 없는 값이어야 합니다.")
    # 원본 은행 번호와 계좌 번호로 공통 명세의 복합 키를 구성한다.
    raw["sender"] = raw["from_bank_id"].astype(str) + ":" + raw["from_account"].astype(str)
    raw["receiver"] = raw["to_bank_id"].astype(str) + ":" + raw["to_account"].astype(str)
    # 새 은행 시야 입력은 원본 은행 문자열 열을 함께 준다(DATA_SPEC §9-6). 정수 ID에서 만들지 않는다.
    banks = [c for c in C.BANK_COLUMNS if c in raw]
    for c in banks:
        if not raw[c].map(lambda v: isinstance(v, str)).all():
            raise ValueError(f"{c}는 원본 문자열이어야 합니다.")
    raw = raw.rename(columns={"amount_usd_est": "amount_usd"})[C.SERVE_TXN_COLUMNS + banks].copy()

    scores = pd.read_parquet(source / "scores.parquet")
    scores = scores.rename(columns={"score_raw": "score"})[C.SCORE_IN_COLUMNS].copy()
    scores["score"] = pd.to_numeric(scores["score"], errors="raise").astype(float)
    rules = pd.read_parquet(source / "rule_hits.parquet", columns=C.RULE_IN_COLUMNS)
    for frame, name in ((raw, "거래"), (scores, "점수"), (rules, "규칙")):
        _validate_ids(frame, name)

    if raw["tx_id"].duplicated().any() or scores["tx_id"].duplicated().any():
        raise ValueError("거래 파일 또는 점수 파일에 중복 거래 ID가 있습니다.")
    raw_days = C.day_of(raw["timestamp"]).set_axis(raw["tx_id"])
    if not scores["tx_id"].isin(raw_days.index).all() or not rules["tx_id"].isin(raw_days.index).all():
        raise ValueError("거래 파일과 매칭되지 않는 점수 또는 규칙이 있습니다.")
    if not scores["day"].eq(scores["tx_id"].map(raw_days)).fillna(False).all():
        raise ValueError("점수 날짜와 거래 날짜가 일치하지 않습니다.")
    if not np.isfinite(scores["score"]).all():
        raise ValueError("모델 점수에 유한하지 않은 값이 있습니다.")
    ranks = scores["rank_in_day"]
    if not pd.api.types.is_integer_dtype(ranks) or not ranks.gt(0).fillna(False).all():
        raise ValueError("일별 순위는 1 이상의 정수여야 합니다.")
    if scores.duplicated(["day", "rank_in_day"]).any():
        raise ValueError("점수 파일에 중복 일별 순위가 있습니다.")

    card = json.loads((source / "model_card.json").read_text(encoding="utf-8"))
    model_id = card["model_run_id"]
    if not isinstance(model_id, str) or not re.fullmatch(r"[\w.-]+", model_id, flags=re.ASCII):
        raise ValueError("모델 카드의 모델 ID를 파일 이름에 쓸 수 없습니다.")
    if scores.empty or not scores["model_run_id"].eq(model_id).fillna(False).all():
        raise ValueError("점수 파일과 모델 카드의 모델 ID가 일치하지 않습니다.")
    metrics = card.get("val_metrics") or {}
    model_card = {
        "model_run_id": model_id,
        "model": card.get("model") or card["model_name"],
        "train_period": _train_period(card),
        "data_version": card["data_version"],
        "val_metrics": metrics.get("headline", metrics),
        "created_at": card.get("created_at"),
        "commit": card.get("commit") or card.get("code_commit"),
    }
    if "seed" in card:
        model_card["seed"] = card["seed"]
    for key in ("scenario", "status", "view_bank"):  # 공통 명세 §7 — C-ref · reference 표시 등
        if card.get(key) is not None:
            model_card[key] = card[key]
    if card.get("note"):
        model_card["note"] = card["note"]  # 예: "무튜닝 기준 모델 — 최종 모델 아님"

    if out.exists():
        raise FileExistsError(f"새 입력 폴더를 지정해 주세요: {out}")
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out.parent) as temp:
        stage = Path(temp) / "inputs"
        stage.mkdir()
        raw.to_parquet(stage / "raw.parquet", index=False)
        scores.to_parquet(stage / "scores.parquet", index=False)
        rules.to_parquet(stage / "rule_hits.parquet", index=False)
        (stage / f"model_card_{model_id}.json").write_text(
            json.dumps(model_card, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
        )
        stage.rename(out)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    prepare_model_sample(args.source, args.out)
    print(f"서빙 빌드 입력 생성 완료: {args.out}")


if __name__ == "__main__":
    main()
