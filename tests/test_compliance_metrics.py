import sqlite3

from prometheus_client import CollectorRegistry

from whiteeye_be.metrics import ComplianceCollector
from whiteeye_be.reviews import ReviewIn, ReviewStore
from whiteeye_be.seed_reviews import seed_reviews

DAY = "2022-09-09"


def registry_for(store):
    registry = CollectorRegistry()
    registry.register(ComplianceCollector(store))
    return registry


def review(store, tx_id, reason="검토 기준에 해당하지 않음", opinion="exclude"):
    return store.add(ReviewIn(tx_id=tx_id, opinion=opinion, reason=reason), DAY, [], f"{DAY}T23:59:59", None)


def test_exclusion_rate_by_rule(tmp_path):
    db_path = tmp_path / "reviews.sqlite"
    store = ReviewStore(db_path)
    store.capture_day(DAY, [(str(i), ["R-02"], True) for i in range(10)])
    for i in range(9):
        review(store, str(i))
    review(store, "0", "추가 자료를 확인 채택", "investigate")
    review(store, "0")
    registry = registry_for(ReviewStore(db_path))
    assert registry.get_sample_value("whiteeye_alerts", {
        "sample": "false", "place": "queue", "rule_id": "R-02",
    }) == 10
    assert registry.get_sample_value("whiteeye_reviews", {
        "sample": "false", "source": "queue", "rule_id": "R-02", "opinion": "exclude",
    }) == 9


def test_short_and_repeated_reasons(tmp_path):
    store = ReviewStore(tmp_path / "reviews.sqlite")
    for i, reason in enumerate(["확 인 함", "확인함", *["정상 거래였음을 확인"] * 3]):
        review(store, str(i), reason)
    registry = registry_for(store)
    assert registry.get_sample_value("whiteeye_review_reason_short", {"sample": "false", "opinion": "exclude"}) == 2
    assert registry.get_sample_value("whiteeye_review_reason_repeated", {"sample": "false"}) == 3


def test_pending_counts_unreviewed_queue(tmp_path):
    store = ReviewStore(tmp_path / "reviews.sqlite")
    store.capture_day(DAY, [(str(i), [], True) for i in range(5)] + [("outside", ["R-02"], False)])
    review(store, "0")
    review(store, "1")
    registry = registry_for(store)
    labels = {"sample": "false", "day": DAY}
    assert registry.get_sample_value("whiteeye_queue_pending", labels) == 3
    assert registry.get_sample_value("whiteeye_rule_outside", labels) == 1
    assert registry.get_sample_value("whiteeye_rule_outside_reviewed", labels) == 0
    review(store, "outside")
    assert registry.get_sample_value("whiteeye_rule_outside_reviewed", labels) == 1


def test_sample_reviews_labeled(tmp_path):
    store = ReviewStore(tmp_path / "reviews.sqlite")
    seed_reviews(store, days=7, seed=7)
    registry = registry_for(store)
    review_family = next(f for f in registry.collect() if f.name == "whiteeye_reviews")
    assert {s.labels["sample"] for s in review_family.samples} == {"true"}
    alerts_before = next(f for f in registry.collect() if f.name == "whiteeye_alerts").samples
    seed_reviews(store, days=7, seed=7)
    assert next(f for f in registry.collect() if f.name == "whiteeye_alerts").samples == alerts_before
    assert store.list() == []


def test_existing_review_remains_visible_after_migration(tmp_path):
    path = tmp_path / "reviews.sqlite"
    with sqlite3.connect(path) as conn:
        conn.executescript("""
            CREATE TABLE reviews (
                id INTEGER PRIMARY KEY, tx_id TEXT, day TEXT, opinion TEXT, reason TEXT,
                related_tx_ids TEXT, visible_until TEXT, alert_received_at TEXT, created_at TEXT
            );
            INSERT INTO reviews VALUES (
                1, 'old', '2022-09-09', 'exclude', '확인함',
                '[]', '2022-09-09T23:59:59', NULL, '2022-12-09T15:00:00'
            );
        """)
    store = ReviewStore(path)
    store.capture_day(DAY, [("old", ["R-02"], False)])
    assert store.history("old")[0]["opinion"] == "exclude"
    registry = registry_for(store)
    assert registry.get_sample_value("whiteeye_rule_outside_reviewed", {"sample": "false", "day": DAY}) == 1
