"""메시지 통로 약속. 운영은 KafkaBus, 테스트는 MemoryBus.

토픽 이름은 stream.txn_topic / alerts_topic, 파티션 1개(순서 보장).

헤더: send(..., headers={...})로 붙인 메시지는 consume에서 "_headers"(dict)로 돌아온다. 헤더가 없으면 그 키도 없다.
지금 헤더를 쓰는 메시지는 시각 표지(mark)의 `traceparent` 하나뿐이다(tracing.py).
"""
from __future__ import annotations

import asyncio
import json
from collections import defaultdict
from collections.abc import AsyncIterator
from typing import Protocol


def dumps(value: dict) -> bytes:
    return json.dumps(value, ensure_ascii=False).encode("utf-8")


def loads(raw: bytes) -> dict:
    return json.loads(raw.decode("utf-8"))


class Bus(Protocol):
    async def start(self) -> None: ...
    async def stop(self) -> None: ...
    async def send(self, topic: str, key: str | None, value: dict,
                   headers: dict[str, str] | None = None) -> None: ...
    def consume(self, topic: str, group: str | None) -> AsyncIterator[dict]: ...


class MemoryBus:
    """테스트 전용. 토픽마다 로그를 두고 소비 그룹마다 읽은 위치를 따로 센다. 값은 JSON을 한 번 거친다."""

    def __init__(self):
        self._log: dict[str, list[dict]] = defaultdict(list)
        self._hdr: dict[str, list[dict[str, str] | None]] = defaultdict(list)
        self._pos: dict[tuple[str, str], int] = defaultdict(int)
        self._new = asyncio.Event()

    async def start(self) -> None: ...
    async def stop(self) -> None: ...

    def put(self, topic: str, value: dict, headers: dict[str, str] | None = None) -> None:
        self._log[topic].append(loads(dumps(value)))
        self._hdr[topic].append(dict(headers) if headers else None)
        self._new.set()

    async def send(self, topic: str, key: str | None, value: dict,
                   headers: dict[str, str] | None = None) -> None:
        self.put(topic, value, headers)

    def log(self, topic: str) -> list[dict]:
        return self._log[topic]

    def headers(self, topic: str) -> list[dict[str, str] | None]:
        """log(topic)와 같은 순서의 헤더 (없으면 None)"""
        return self._hdr[topic]

    def poll(self, topic: str, group: str) -> list[dict]:
        start = self._pos[(topic, group)]
        out = self._log[topic][start:]
        self._pos[(topic, group)] = start + len(out)
        return out

    async def consume(self, topic: str, group: str | None) -> AsyncIterator[dict]:
        group = group or f"_anon{id(object())}"
        self._pos[(topic, group)] = len(self._log[topic])  # 그룹 없음 = 지금부터
        while True:
            start = self._pos[(topic, group)]
            for i, m in enumerate(self.poll(topic, group)):
                h = self._hdr[topic][start + i]
                yield {**m, "_offset": start + i, **({"_headers": dict(h)} if h else {})}
            if self._pos[(topic, group)] < len(self._log[topic]):
                continue                             # 넘겨주는 사이 더 왔다 — 기다리면 그 신호를 놓친다
            self._new.clear()
            await self._new.wait()


class KafkaBus:
    """aiokafka. 그룹이 있으면 커밋한 offset부터(처음이면 earliest), 그룹이 없으면 지금 끝부터 읽는다.

    그룹이 있으면 자동 커밋을 끄고, **호출한 쪽이 mark 메시지 처리를 끝낸 뒤**(다음 메시지를 달라고 할 때)
    보낸 것을 flush하고 offset을 커밋한다 → 최소 한 번 전달. 커밋 전에 죽으면 마지막 mark 뒤부터 다시 오고,
    중복은 받는 쪽(Received · alert_log)이 무시한다.
    """

    def __init__(self, bootstrap: str, topics: list[str]):
        self.bootstrap, self.topics = bootstrap, topics
        self._producer = None

    async def start(self) -> None:
        from aiokafka import AIOKafkaProducer
        from aiokafka.admin import AIOKafkaAdminClient, NewTopic
        from aiokafka.errors import TopicAlreadyExistsError

        admin = AIOKafkaAdminClient(bootstrap_servers=self.bootstrap)
        await admin.start()
        try:
            existing = set(await admin.list_topics())
            new = [NewTopic(t, num_partitions=1, replication_factor=1) for t in self.topics if t not in existing]
            if new:
                try:
                    await admin.create_topics(new)
                except TopicAlreadyExistsError:
                    pass
        finally:
            await admin.close()
        self._producer = AIOKafkaProducer(bootstrap_servers=self.bootstrap, value_serializer=dumps,
                                          key_serializer=lambda k: k.encode() if k else None, linger_ms=5,
                                          max_batch_size=1024 * 1024)  # 운영기록 개선 1: 16KB → 1MB
        await self._producer.start()

    async def stop(self) -> None:
        if self._producer:
            await self._producer.stop()

    async def send(self, topic: str, key: str | None, value: dict,
                   headers: dict[str, str] | None = None) -> None:
        kafka_headers = [(k, v.encode("utf-8")) for k, v in headers.items()] if headers else None
        await self._producer.send(topic, value, key=key, headers=kafka_headers)

    async def flush(self) -> None:
        await self._producer.flush()

    async def consume(self, topic: str, group: str | None) -> AsyncIterator[dict]:
        from aiokafka import AIOKafkaConsumer, TopicPartition

        if group:
            c = AIOKafkaConsumer(topic, bootstrap_servers=self.bootstrap, group_id=group,
                                 auto_offset_reset="earliest", enable_auto_commit=False,
                                 value_deserializer=loads)
            await c.start()
        else:
            c = AIOKafkaConsumer(bootstrap_servers=self.bootstrap, value_deserializer=loads)
            await c.start()
            tp = TopicPartition(topic, 0)
            c.assign([tp])
            await c.seek_to_end(tp)
            await c.position(tp)  # 끝 위치를 지금 확정 — 이후 보낸 것부터 받음
        try:
            async for rec in c:
                h = {k: v.decode("utf-8") for k, v in rec.headers} if rec.headers else None
                yield {**rec.value, "_offset": rec.offset, **({"_headers": h} if h else {})}
                if group and rec.value.get("kind") == "mark":
                    if self._producer:
                        await self._producer.flush()
                    await c.commit()
        finally:
            await c.stop()
