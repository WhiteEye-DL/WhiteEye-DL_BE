"""HTTP가 없는 소비자(scorer · audit)의 상태 확인용 심장 박동 파일.

docker healthcheck: `python -m whiteeye_be.health scorer` → 파일이 30초 안에 갱신됐으면 0.
"""
from __future__ import annotations

import asyncio
import sys
import tempfile
import time
from pathlib import Path


def beat_path(name: str) -> Path:
    return Path(tempfile.gettempdir()) / f"whiteeye-{name}.beat"


async def heartbeat(name: str, every: float = 5.0) -> None:
    p = beat_path(name)
    while True:
        p.write_text(str(time.time()))
        await asyncio.sleep(every)


def check(name: str, max_age: float = 30.0) -> bool:
    p = beat_path(name)
    return p.exists() and time.time() - p.stat().st_mtime < max_age


if __name__ == "__main__":
    sys.exit(0 if check(sys.argv[1]) else 1)
