"""모델(AI) · 서비스 사이의 파일 약속 (docs/API.md 4장)과 서빙 파일 읽기."""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

import pandas as pd

# 입력 (AI 저장소 공통 이름)
TXN_COLUMNS = ["tx_id", "timestamp", "sender", "receiver", "amount_paid", "payment_currency",
               "amount_received", "receiving_currency", "payment_format"]
SCORE_IN_COLUMNS = ["tx_id", "day", "score", "rank_in_day", "model_run_id"]
RULE_IN_COLUMNS = ["tx_id", "rule_id", "reason_text"]
# 은행 시야 빌드용 원본 은행 문자열(DATA_SPEC §9-6). 정수로 바꾸면 012와 0012가 합쳐지므로 문자열 그대로 쓴다.
BANK_COLUMNS = ["from_bank", "to_bank"]

# 서빙 파일
SERVE_TXN_COLUMNS = TXN_COLUMNS + ["amount_usd"]
SERVE_SCORE_COLUMNS = SERVE_TXN_COLUMNS + ["day", "score", "rank_in_day", "model_run_id",
                                           "rule_ids", "criteria"]
QUEUE_COLUMNS = ["day", "rank", "tx_id", "cluster_id", "related_tx_ids"]
MINUTE_COLUMNS = ["minute", "n_transactions"]

TRANSACTIONS_FILE = "transactions.parquet"
SCORES_FILE = "scores.parquet"
RULE_HITS_FILE = "rule_hits.parquet"
CLOSE_QUEUE_FILE = "close_queue.parquet"
MINUTES_FILE = "minute_counts.parquet"
VIEW_FILE = "view.json"          # {"view_bank": "070"} — 은행 시야 빌드. 없거나 null이면 전체 시야
SERVING_FILES = [TRANSACTIONS_FILE, SCORES_FILE, RULE_HITS_FILE, CLOSE_QUEUE_FILE, MINUTES_FILE]
MODEL_CARD_GLOB = "model_card_*.json"

# 서빙 파일에 절대 들어가면 안 되는 열
FORBIDDEN_COLUMNS = {"true_label", "split", "pattern_id", "group_id"}


@dataclass
class Serving:
    txns: pd.DataFrame
    scores: pd.DataFrame
    rule_hits: pd.DataFrame
    close_queue: pd.DataFrame
    minutes: pd.DataFrame
    model_cards: list[dict]
    view_bank: str | None = None


def day_of(ts: pd.Series) -> pd.Series:
    return ts.dt.strftime("%Y-%m-%d")


def load_serving(data_dir: Path) -> Serving:
    data_dir = Path(data_dir)
    txns = pd.read_parquet(data_dir / TRANSACTIONS_FILE)
    txns["day"] = day_of(txns["timestamp"])
    scores = pd.read_parquet(data_dir / SCORES_FILE)
    minutes = pd.read_parquet(data_dir / MINUTES_FILE)
    minutes["day"] = day_of(minutes["minute"])
    cards = [json.loads(p.read_text(encoding="utf-8"))
             for p in sorted(data_dir.glob(MODEL_CARD_GLOB))]
    view = data_dir / VIEW_FILE
    view_bank = json.loads(view.read_text(encoding="utf-8")).get("view_bank") if view.exists() else None
    return Serving(txns=txns, scores=scores,
                   rule_hits=pd.read_parquet(data_dir / RULE_HITS_FILE),
                   close_queue=pd.read_parquet(data_dir / CLOSE_QUEUE_FILE),
                   minutes=minutes, model_cards=cards, view_bank=view_bank)
