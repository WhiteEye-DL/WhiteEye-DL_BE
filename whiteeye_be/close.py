"""하루 마감 — 그날 24:00 기준 확정 목록 · 목록 밖 규칙 경보 · 관측 연결 묶음."""
from __future__ import annotations

from dataclasses import dataclass

import pandas as pd

from .config import Settings
from .contracts import QUEUE_COLUMNS, Serving
from .queue import QueueCounts, counts, rule_outside, top_k
from .related import RelatedIndex, clusters, hub_accounts


@dataclass
class DayClose:
    day: str
    counts: QueueCounts
    n_clusters: int
    queue: pd.DataFrame
    rule_outside: pd.DataFrame


def day_end(day: str) -> pd.Timestamp:
    return pd.Timestamp(day) + pd.Timedelta(days=1) - pd.Timedelta(microseconds=1)


def close_day(serving: Serving, index: RelatedIndex, day: str, settings: Settings) -> DayClose:
    until = day_end(day)
    q = top_k(serving.scores, day, until, settings.k)
    related = {tx: [i.tx_id for i in index.related(tx, until, settings).items] for tx in q["tx_id"]}
    hubs = hub_accounts(serving.txns, day, settings.hub_top_pct)
    cl = clusters(q["tx_id"].tolist(), related, serving.txns, hubs)
    q = q.assign(cluster_id=q["tx_id"].map(cl),
                 related_tx_ids=[";".join(related[t]) for t in q["tx_id"]])
    rest = [c for c in q.columns if c not in QUEUE_COLUMNS]
    return DayClose(day=day, counts=counts(serving.scores, day, until, settings.k),
                    n_clusters=len(set(cl.values())), queue=q[QUEUE_COLUMNS + rest],
                    rule_outside=rule_outside(serving.scores, day, until, settings.k))
