"""진짜 모델 파일이 오기 전까지 쓰는 가짜 입력 (AI 저장소 공통 형식과 같은 칸).

python -m whiteeye_be.fake_data --out data/fake_inputs --seed 7
"""
from __future__ import annotations

import argparse
import json
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pandas as pd

from .contracts import TXN_COLUMNS

USD_PER_UNIT = {"US Dollar": 1.0, "Euro": 1.1, "Yen": 0.007}
FORMATS = ["ACH", "Wire", "Cheque", "Credit Card", "Cash"]
RULES = {
    "R-01": "고액 송금 (USD 10,000 이상)",
    "R-02": "24시간 내 잦은 송금",
    "R-03": "보낸 통화와 받은 통화가 다름",
    "R-04": "새 상대 계좌로 큰 금액",
    "R-05": "고액 기준 바로 아래 금액 반복",
}
MODEL_RUN_ID = "fake-v1"


@dataclass
class FakeInputs:
    raw: pd.DataFrame
    scores: pd.DataFrame
    rule_hits: pd.DataFrame
    model_card: dict
    planted: dict[str, list[list[str]]] = field(default_factory=dict)


def _accounts(rng: np.random.Generator, n: int) -> list[str]:
    return [f"{int(b):03d}-{int(a):06d}" for b, a in zip(rng.integers(1, 30, n), rng.integers(0, 10**6, n))]


def make_fake(seed: int, days: list[str], n_background: int,
              rule_alerts_per_day: dict[str, int]) -> FakeInputs:
    rng = np.random.default_rng(seed)
    accts = _accounts(rng, 400)
    cur_names = list(USD_PER_UNIT)
    rows: list[dict] = []

    def add(ts, s, r, amount, pay="US Dollar", recv=None, tag=None):
        recv = recv or pay
        rows.append({"timestamp": ts, "sender": s, "receiver": r,
                     "amount_paid": round(float(amount), 2), "payment_currency": pay,
                     "amount_received": round(float(amount) * USD_PER_UNIT[pay] / USD_PER_UNIT[recv], 2),
                     "receiving_currency": recv, "payment_format": FORMATS[int(rng.integers(len(FORMATS)))],
                     "tag": tag})

    for d in days:
        start = pd.Timestamp(d)
        secs = np.sort(rng.integers(0, 86400, n_background))
        for sec in secs:
            s, r = rng.choice(accts, 2, replace=False)
            pay = cur_names[int(rng.choice(3, p=[0.7, 0.2, 0.1]))]
            recv = pay if rng.random() < 0.9 else cur_names[int(rng.integers(3))]
            add(start + pd.Timedelta(seconds=int(sec)), s, r, rng.lognormal(7, 1.2), pay, recv, "bg")
    # 환율 근거: 모든 통화 → US Dollar 거래를 첫날에 하나씩
    for i, c in enumerate(cur_names):
        add(pd.Timestamp(days[0]) + pd.Timedelta(minutes=5 + i), accts[i], accts[i + 1], 1000, c, "US Dollar", "bg")

    planted: dict[str, list[list[str]]] = {"cycle": [], "fan_out": [], "chain": []}
    pid = 0

    def plant(kind, steps):
        nonlocal pid
        tag = f"{kind}:{pid}"
        pid += 1
        for ts, s, r, amt in steps:
            add(ts, s, r, amt, tag=tag)
        return tag

    tags: dict[str, list[str]] = {"cycle": [], "fan_out": [], "chain": []}
    for d in days[1:]:
        base = pd.Timestamp(d)
        for c in range(2):
            a, b, x = (f"CYC{d[-2:]}{c}-{n}" for n in "ABC")
            t0 = base + pd.Timedelta(hours=9 + 4 * c)
            tags["cycle"].append(plant("cycle", [(t0, a, b, 9000), (t0 + pd.Timedelta(minutes=40), b, x, 8800),
                                                 (t0 + pd.Timedelta(minutes=90), x, a, 8600)]))
        s = f"FAN{d[-2:]}-S"
        t0 = base + pd.Timedelta(hours=11)
        tags["fan_out"].append(plant("fan_out", [(t0 + pd.Timedelta(minutes=10 * i), s, f"FAN{d[-2:]}-R{i}", 3000)
                                                 for i in range(1, 5)]))
        t0 = base + pd.Timedelta(hours=14)
        tags["chain"].append(plant("chain", [(t0 + pd.Timedelta(minutes=30 * i), f"CHN{d[-2:]}-P{i}",
                                               f"CHN{d[-2:]}-P{i + 1}", 7000 - 100 * i) for i in range(1, 5)]))

    df = pd.DataFrame(rows).sort_values("timestamp", kind="mergesort").reset_index(drop=True)
    df["tx_id"] = df.index.astype(str)
    for kind, ts in tags.items():
        planted[kind] = [df.loc[df["tag"] == t, "tx_id"].tolist() for t in ts]
    df["day"] = df["timestamp"].dt.strftime("%Y-%m-%d")

    # 규칙 경보: 재생일 배경 거래에서 정해진 수만큼
    hits = []
    for d, n in rule_alerts_per_day.items():
        pool = df.loc[(df["day"] == d) & (df["tag"] == "bg"), "tx_id"].to_numpy()
        for tx in rng.choice(pool, n, replace=False):
            for rid in rng.choice(list(RULES), int(rng.integers(1, 3)), replace=False):
                hits.append({"tx_id": tx, "rule_id": rid, "reason_text": RULES[rid]})
    rule_hits = pd.DataFrame(hits, columns=["tx_id", "rule_id", "reason_text"])

    # 점수: 재생일만. 심은 패턴은 높게, 규칙 경보는 고르게(일부는 상위 K 안, 일부는 밖)
    sc = df[df["day"].isin(days[1:])].copy()
    score = rng.normal(-3, 1, len(sc))
    is_planted = sc["tag"] != "bg"
    score[is_planted.to_numpy()] = rng.normal(4, 0.5, int(is_planted.sum()))
    is_rule = sc["tx_id"].isin(set(rule_hits["tx_id"])).to_numpy()
    score[is_rule] = rng.uniform(-3, 5, int(is_rule.sum()))
    sc["score"] = np.round(score, 6)
    sc["true_label"] = is_planted.astype(int).to_numpy()
    sc["_n"] = sc["tx_id"].astype(int)
    sc = sc.sort_values(["day", "score", "_n"], ascending=[True, False, True], kind="mergesort")
    sc["rank_in_day"] = sc.groupby("day").cumcount() + 1
    sc["model_run_id"] = MODEL_RUN_ID
    scores = sc[["tx_id", "day", "score", "rank_in_day", "model_run_id", "true_label"]].reset_index(drop=True)

    card = {"model_run_id": MODEL_RUN_ID, "model": "가짜 점수 (개발용)", "train_period": None,
            "data_version": "fake", "val_metrics": {}, "seed": seed, "commit": None}
    return FakeInputs(raw=df[TXN_COLUMNS].reset_index(drop=True), scores=scores,
                      rule_hits=rule_hits, model_card=card, planted=planted)


def write_inputs(fi: FakeInputs, out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    fi.raw.to_parquet(out / "raw.parquet", index=False)
    fi.scores.to_parquet(out / "scores.parquet", index=False)
    fi.rule_hits.to_parquet(out / "rule_hits.parquet", index=False)
    (out / f"model_card_{fi.model_card['model_run_id']}.json").write_text(
        json.dumps(fi.model_card, ensure_ascii=False, indent=2), encoding="utf-8")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--background", type=int, default=3000)
    a = ap.parse_args()
    days = ["2022-09-08", "2022-09-09", "2022-09-10"]
    write_inputs(make_fake(a.seed, days, a.background, {"2022-09-09": 12, "2022-09-10": 25}), a.out)
    print(f"wrote {a.out}")


if __name__ == "__main__":
    main()
