"""테스트용: 메모리 통로를 한 번에 다 비운다 (보내기 → scorer → 받기).

운영 경로는 stream.run_scorer · stream.run_receiver(비동기)이고, 진짜 Kafka 확인은 test_kafka_e2e.py.
여기서는 같은 순수 함수(Publisher.window · score_messages · engine.apply)를 동기로 이어 붙인다.
"""
from whiteeye_be.bus import MemoryBus
from whiteeye_be.stream import Publisher, alerts_topic, score_messages, scores_by_id, txn_topic


class Pump:
    def __init__(self, engine, serving, bus: MemoryBus | None = None, run_id: str = "test", apply=None):
        self.e, self.bus, self.run_id = engine, bus or MemoryBus(), run_id
        self.apply = apply or engine.apply   # API 테스트는 app.state.handle (지표까지)
        self.pub = Publisher(serving)
        self.scores = scores_by_id(serving)

    def flush(self) -> list[str]:
        tx, al = txn_topic(self.run_id), alerts_topic(self.run_id)
        while (w := self.e.take_window()) is not None:
            for m in self.pub.window(*w):
                self.bus.put(tx, m)
        for m in score_messages(self.bus.poll(tx, "scorer"), self.scores):
            self.bus.put(al, m)
        events: list[str] = []
        for m in self.bus.poll(al, "api"):
            events += self.apply(m)
        return events

    def load(self, day, start=None):
        self.e.load(day, start)
        return self.flush()

    def advance(self, secs: float) -> list[str]:
        self.e.step(secs)
        return self.flush()
