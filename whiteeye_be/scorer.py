"""scorer 소비자 — transactions를 소비 그룹 `whiteeye-scorer`로 읽어 점수 있는 거래만 alerts로 넘긴다.

offset은 mark까지 alerts로 보내고 flush한 **뒤에** 커밋한다(최소 한 번 전달, bus.KafkaBus 참고).

python -m whiteeye_be.scorer
"""
from __future__ import annotations

import asyncio

from .bus import KafkaBus
from .config import Settings
from .contracts import load_serving
from .health import heartbeat
from .stream import SCORER_GROUP, alerts_topic, run_scorer, scores_by_id, txn_topic


def main() -> None:
    s = Settings.from_env()
    scores = scores_by_id(load_serving(s.data_dir))

    async def go():
        bus = KafkaBus(s.kafka, [txn_topic(s.run_id), alerts_topic(s.run_id)])
        await bus.start()
        hb = asyncio.create_task(heartbeat("scorer"))
        try:
            await run_scorer(bus, scores, s.run_id, SCORER_GROUP)
        finally:
            hb.cancel()
            await bus.stop()

    asyncio.run(go())


if __name__ == "__main__":
    main()
