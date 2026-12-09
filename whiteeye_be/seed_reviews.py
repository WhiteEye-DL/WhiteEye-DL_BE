"""준법감시 대시보드용 가짜 경보와 의견만 채운다."""
from __future__ import annotations

import argparse
from datetime import date, datetime, time, timedelta
import json
import random

from .config import Settings
from .reviews import ReviewStore


def seed_reviews(store: ReviewStore, days: int, seed: int) -> None:
    rng = random.Random(seed)
    alerts = {}
    reviews = []
    for ago in range(days, 0, -1):
        day = date.today() - timedelta(days=ago)
        closed_at = datetime.combine(day, time(23, 59))
        alerts[day.isoformat()] = rows = []
        for group, rule_ids in enumerate([["R-02"], ["R-03"], ["R-04"], []]):
            for i in range(12):
                tx_id = f"sample-{day}-{group}-{i}"
                in_queue = not rule_ids or i < 8
                rows.append((tx_id, rule_ids, in_queue))
                if group != 0 and i >= 9:
                    continue
                excluded = i < (11, 5, 2, 3)[group]
                opinion = "exclude" if excluded else rng.choice(["investigate", "priority_report"])
                reason = "확인함" if i % 5 == 0 else "거래 소명 자료를 확인함"
                received = closed_at - timedelta(seconds=rng.randint(40, 1800))
                reviews.append((tx_id, day.isoformat(), opinion, reason, closed_at.isoformat(),
                                received.isoformat(), closed_at.isoformat(), json.dumps(rule_ids), in_queue))
    store.replace_samples(alerts, reviews)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--days", type=int, default=7)
    parser.add_argument("--seed", type=int, default=7)
    args = parser.parse_args()
    if args.days < 1:
        parser.error("--days에는 1 이상의 값을 넣어 주세요")
    seed_reviews(ReviewStore(Settings.from_env().db_path), args.days, args.seed)
    print(f"예시 경보와 의견 {args.days}일치 생성")


if __name__ == "__main__":
    main()
