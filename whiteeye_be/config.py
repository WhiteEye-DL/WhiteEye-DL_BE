"""서비스 설정값. 테스트는 작은 k를 쓴다."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path

# 화면의 「1초 = N분」 → 실제 1초에 흐르는 재생 초
SPEEDS: dict[int, int] = {1: 60, 10: 600, 60: 3600}


@dataclass(frozen=True)
class Settings:
    k: int = 500
    hops: int = 2
    window: timedelta = timedelta(hours=24)
    related_limit: int = 10
    hub_top_pct: float = 0.001
    top_per_day_factor: int = 3
    data_dir: Path = field(default_factory=lambda: Path("data/serve"))
    db_path: Path = field(default_factory=lambda: Path("data/reviews.sqlite"))
    tick_seconds: float = 1.0
    kafka: str = "localhost:9092"
    run_id: str = "whiteeye"
    scorer_in_app: bool = False
    review_generator: str = "template"            # template · stored (유료 API 없음, D-F2)
    review_store: Path = field(default_factory=lambda: Path("data/review_opinions"))
    laws_path: Path | None = None                 # 법령 조각 laws.jsonl (가공 데이터, 저장소 밖 · 팀 드라이브)
    research_dir: Path | None = None              # 연구 결과 파일 폴더 (INTERFACE §7-3). 없으면 연구 API는 빈 목록
    read_only: bool = False                       # 공개 시연용 — API 쓰기(POST · PUT)를 모두 403으로 막음
    admin_token: str | None = None                # 읽기 전용이어도 이 값을 X-WhiteEye-Admin-Token으로 보낸 쓰기는 통과(발표자 준비용)

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            k=int(os.environ.get("WHITEEYE_K", 500)),
            data_dir=Path(os.environ.get("WHITEEYE_DATA_DIR", "data/serve")),
            db_path=Path(os.environ.get("WHITEEYE_DB_PATH", "data/reviews.sqlite")),
            kafka=os.environ.get("WHITEEYE_KAFKA", "localhost:9092"),
            run_id=os.environ.get("WHITEEYE_RUN_ID", "whiteeye"),
            scorer_in_app=os.environ.get("WHITEEYE_SCORER_IN_APP", "0") == "1",
            review_generator=os.environ.get("WHITEEYE_REVIEW_GENERATOR", "template"),
            review_store=Path(os.environ.get("WHITEEYE_REVIEW_STORE", "data/review_opinions")),
            laws_path=Path(os.environ["WHITEEYE_LAWS_PATH"]) if os.environ.get("WHITEEYE_LAWS_PATH") else None,
            research_dir=(Path(os.environ["WHITEEYE_RESEARCH_DIR"])
                          if os.environ.get("WHITEEYE_RESEARCH_DIR") else None),
            read_only=os.environ.get("WHITEEYE_READ_ONLY", "").strip().lower() in ("1", "true", "yes", "on"),
            admin_token=os.environ.get("WHITEEYE_ADMIN_TOKEN") or None,
        )
