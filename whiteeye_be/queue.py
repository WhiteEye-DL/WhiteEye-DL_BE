"""오늘 검토 목록 (가) — 모델 위험도 상위 K건. 규칙은 자리를 차지하지 않고 표시만 한다.

모든 함수는 「그날, until 시각까지의 거래」에 대한 순수 함수다.
until이 그날 끝이면 확정 목록, 재생 중 시각이면 잠정 목록이다.
"""
from __future__ import annotations

from dataclasses import dataclass

import pandas as pd


@dataclass(frozen=True)
class QueueCounts:
    n_rule_hits: int
    n_rule_in_queue: int
    n_rule_outside: int


def ranked(scores: pd.DataFrame, day: str, until: pd.Timestamp) -> pd.DataFrame:
    """그날 until까지의 행을 (score 내림, rank_in_day 오름)으로 세우고 rank(1부터)를 붙인다."""
    rows = scores[(scores["day"] == day) & (scores["timestamp"] <= until)]
    rows = rows.sort_values(["score", "rank_in_day"], ascending=[False, True], kind="mergesort")
    return rows.assign(rank=range(1, len(rows) + 1)).reset_index(drop=True)


def top_k(scores: pd.DataFrame, day: str, until: pd.Timestamp, k: int) -> pd.DataFrame:
    return ranked(scores, day, until).head(k)


def rule_outside(scores: pd.DataFrame, day: str, until: pd.Timestamp, k: int) -> pd.DataFrame:
    r = ranked(scores, day, until)
    return r[(r["rule_ids"] != "") & (r["rank"] > k)].reset_index(drop=True)


def counts(scores: pd.DataFrame, day: str, until: pd.Timestamp, k: int) -> QueueCounts:
    r = ranked(scores, day, until)
    hit = r["rule_ids"] != ""
    inside = int((hit & (r["rank"] <= k)).sum())
    return QueueCounts(n_rule_hits=int(hit.sum()), n_rule_in_queue=inside,
                       n_rule_outside=int(hit.sum()) - inside)
