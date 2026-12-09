"""정합성 대조 — 보낸 · 받은 · 기대한 거래를 맞춰 본다 (순수 함수). 인프라가 아니라 「결과가 맞는지」를 관측."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Reconciled:
    missing: int       # 와야 하는데 안 온 것
    duplicate: int     # 2번 이상 온 것 (저장은 한 번)
    unexpected: int    # 오면 안 되는데 온 것


def reconcile(published_ids: set[str], received: dict[str, int], expected_ids: set[str]) -> Reconciled:
    should = expected_ids & published_ids
    return Reconciled(
        missing=len(should - received.keys()),
        duplicate=sum(1 for n in received.values() if n >= 2),
        unexpected=len(received.keys() - expected_ids),
    )
