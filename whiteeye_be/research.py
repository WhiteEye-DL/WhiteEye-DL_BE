"""연구 결과 읽기 전용 — 공통 연동 명세 INTERFACE §7-3 (AI가 미리 계산한 정적 파일).

결과 묶음(run) 하나 = 파일 3개. AI `docs/result_contract`(exp/bank070-weekend)와 같은 두 가지 배치를 읽는다.
- `<이름>.manifest.json` · `<이름>.metrics.json` · `<이름>.case_comparison.json` (같은 폴더)
- `<폴더>/manifest.json` · `metrics.json` · `case_comparison.json` (하위 폴더 하나 = 묶음 하나)
BE는 계산하지 않고, 공통 명세 스키마(`vendor/spec_schemas/`)로 검사한 뒤 그대로 내준다.
잘못된 파일이 있으면 서버를 띄우지 않는다 — 정답 라벨 · 패턴 ID가 섞인 파일을 화면에 내보내지 않기 위해서다.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from jsonschema import Draft202012Validator

SCHEMAS = Path(__file__).parent / "vendor" / "spec_schemas"
PARTS = {"manifest": "research_manifest.schema.json",
         "metrics": "research_metrics.schema.json",
         "case_comparison": "research_case_comparison.schema.json"}
SAME_AS_MANIFEST = ("run_id", "bank_id", "scenario", "model_id", "status")   # 묶음 안 행은 manifest와 같아야 함


class ResearchResultsError(ValueError):
    pass


@dataclass
class ResearchResults:
    runs: list[dict] = field(default_factory=list)
    metrics: list[dict] = field(default_factory=list)
    case_comparison: list[dict] = field(default_factory=list)


def _validators() -> dict[str, Draft202012Validator]:
    return {part: Draft202012Validator(json.loads((SCHEMAS / name).read_text(encoding="utf-8")))
            for part, name in PARTS.items()}


def _errors(validator: Draft202012Validator, doc) -> list[str]:
    return [f"{'/'.join(map(str, e.path)) or '(전체)'}: {e.message}" for e in validator.iter_errors(doc)]


def _check_run(name: str, doc: dict, validators) -> None:
    def fail(where: str, why: str):
        raise ResearchResultsError(f"{name} {where}: {why}")

    for part in ("metrics", "case_comparison"):
        if not isinstance(doc[part], list):
            fail(part, "목록이어야 해요")
    if not isinstance(doc["manifest"], dict):
        fail("manifest", "객체여야 해요")
    if errs := _errors(validators["manifest"], doc["manifest"]):
        fail("manifest", errs[0])
    manifest = doc["manifest"]
    for part in ("metrics", "case_comparison"):
        for i, row in enumerate(doc[part]):
            if errs := _errors(validators[part], row):
                fail(f"{part}[{i}]", errs[0])
            for key in SAME_AS_MANIFEST:
                if row[key] != manifest[key]:
                    fail(f"{part}[{i}]", f"{key}={row[key]!r}가 manifest({manifest[key]!r})와 달라요")
    for i, row in enumerate(doc["case_comparison"]):
        if row.get("rank_global") is not None and row["scenario"] != "C-ref":
            fail(f"case_comparison[{i}]", "rank_global은 C-ref에서만 둬요(INTERFACE §7-3)")


def _read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        raise ResearchResultsError(f"{path.name}: JSON이 아니에요 ({e})") from e


def _bundles(directory: Path) -> list[tuple[str, dict[str, Path]]]:
    """(묶음 이름, {부분: 파일}) 목록. 파일이 하나라도 빠지면 오류."""
    found: list[tuple[str, dict[str, Path]]] = []
    for m in sorted(directory.glob("*.manifest.json")):
        stem = m.name[: -len(".manifest.json")]
        found.append((stem, {part: directory / f"{stem}.{part}.json" for part in PARTS}))
    for m in sorted(directory.glob("*/manifest.json")):
        found.append((f"{m.parent.name}/", {part: m.parent / f"{part}.json" for part in PARTS}))
    for name, files in found:
        missing = [p.name for p in files.values() if not p.is_file()]
        if missing:
            raise ResearchResultsError(f"{name}: 묶음 파일이 빠졌어요 ({', '.join(missing)})")
    return found


def load_research(directory: Path) -> ResearchResults:
    directory = Path(directory)
    if not directory.is_dir():
        raise ResearchResultsError(f"연구 결과 폴더 없음: {directory}")
    validators = _validators()
    out, seen = ResearchResults(), {}
    for name, files in _bundles(directory):
        doc = {part: _read_json(path) for part, path in files.items()}
        _check_run(name, doc, validators)
        run_id = doc["manifest"]["run_id"]
        if run_id in seen:
            raise ResearchResultsError(f"{name}: run_id {run_id!r}가 {seen[run_id]}와 겹쳐요")
        seen[run_id] = name
        out.runs.append(doc["manifest"])
        out.metrics.extend(doc["metrics"])
        out.case_comparison.extend(doc["case_comparison"])
    return out


def pick(rows: list[dict], **filters) -> list[dict]:
    """값이 None이 아닌 조건만 적용 (쿼리 문자열에서 온 값끼리 문자열로 비교)."""
    want = {k: str(v) for k, v in filters.items() if v is not None}
    return [r for r in rows if all(str(r.get(k)) == v for k, v in want.items())]
