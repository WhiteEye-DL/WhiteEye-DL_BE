"""RAG 지식베이스 법령 조각(laws.jsonl, 이재혁 작성)을 검증기에서 읽는다.

- 조각 ID: `<법령코드>-제N조[의M]-<조각번호>` 예) `FTRA_Rep-제3조-1`
- 법령코드: FTRA_Act(특금법) · FTRA_Enf(시행령) · FTRA_Rep(보고 및 감독규정) · AML_CFT(업무규정)
- 국내 법령 인용은 이 조각 ID 를 `doc_id` 로 쓴다(spec INTERFACE §3). 법령명 · 번호 · 시행일 · 조 · 제목은
  LLM 이 쓰지 않고 이 파일에서 가져온다.

검색 · 생성 코드는 여기 두지 않는다(이재혁 담당). 읽기와 대조만 한다.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path

LAW_CODES = {"FTRA_Act": "특정금융정보법", "FTRA_Enf": "특정금융정보법 시행령",
             "FTRA_Rep": "보고 및 감독규정", "AML_CFT": "자금세탁방지 업무규정"}
CHUNK_ID_RE = re.compile(r"^(FTRA_Act|FTRA_Enf|FTRA_Rep|AML_CFT)-(제\d+조(?:의\d+)?)-(\d+)$")
REQUIRED = ("id", "law", "no", "effective", "article", "title", "part", "parts", "text")


@dataclass(frozen=True)
class LawChunk:
    id: str
    law: str
    no: str
    effective: str
    article: str
    title: str
    part: int
    parts: int
    text: str
    chapter: str = ""
    note: str = ""


def squash(s: str) -> str:
    """공백 · 줄바꿈을 모두 지운 비교용 문자열."""
    return re.sub(r"\s+", "", s)


def load_laws(path: str | Path) -> dict[str, LawChunk]:
    out: dict[str, LawChunk] = {}
    for n, line in enumerate(Path(path).read_text("utf-8").splitlines(), 1):
        if not line.strip():
            continue
        d = json.loads(line)
        miss = [k for k in REQUIRED if k not in d]
        if miss:
            raise ValueError(f"{path}:{n} 필수 칸 없음 {miss}")
        if d["id"] in out:
            raise ValueError(f"{path}:{n} 조각 ID 중복 {d['id']}")
        out[d["id"]] = LawChunk(**{k: d[k] for k in REQUIRED}, chapter=d.get("chapter", ""), note=d.get("note", ""))
    return out


def kb_version(path: str | Path) -> str:
    """심사 의견 `generator.kb_version` 에 쓸 값: laws-<SHA-256 앞 12자리>."""
    return "laws-" + hashlib.sha256(Path(path).read_bytes()).hexdigest()[:12]


# 문장부호 표기 차이(내용이 아님)만 같은 글자로 맞춘다. 숫자 · 낱말 · 부정어는 건드리지 않는다.
_PUNCT_FOLD = str.maketrans({
    "ㆍ": "·", "·": "·", "・": "·", "･": "·", "‧": "·", "∙": "·",  # ㆍ · ・ ･ ‧ ∙
    "“": '"', "”": '"', "„": '"', "‟": '"', "″": '"', "＂": '"',  # “ ” „ ‟ ″ ＂
    "‘": "'", "’": "'", "‚": "'", "‛": "'", "′": "'", "＇": "'",  # ‘ ’ ‚ ‛ ′ ＇
    "‐": "-", "‑": "-", "‒": "-", "–": "-", "—": "-", "−": "-",  # ‐ ‑ ‒ – — −
})


def norm_quote(s: str) -> str:
    """인용 대조용: 공백 · 줄바꿈 제거 + 가운뎃점 · 따옴표 · 줄표 표기 통일."""
    return squash(s).translate(_PUNCT_FOLD)


# 인용이 이 말 바로 앞에서 끊기면 뜻이 뒤집힌다(조사 · 연결 어미 한 토막은 건너뛰고 본다).
# 예) 원문 "누설하여서는 아니 된다" 를 "누설하여서는" · "누설" 까지만 인용, "알려서는 아니 된다" 를 "알려서" 까지만 인용,
#     "사용할 수 없다" 를 "사용" 까지만 인용(12/10 이재혁 #6 리뷰: `하여서는` · `할수` 앞 절단 누락),
#     "수리되지 아니한" · "식별될 수 없도록" · "받을 수 없다" 를 어간까지만 인용(12/11 #10 리뷰: `되지` · `될수` · `을수`).
_NEG_AFTER = re.compile(r"^(?:는|은|도|서는|서도|지|게|하지|하지는|지는|하여서는|하여서도|해서는|할수|되지|될수|을수)?"
                        r"(?:아니|않|못|없|말아야|말것)")
_NUM_HEAD = "0123456789천백만억조"


@dataclass(frozen=True)
class QuoteMatch:
    found: bool                 # 원문의 연속 구간인가(공백 · 문장부호 표기 차이 허용)
    cut_negation: bool = False  # 모든 출현 위치에서 바로 뒤가 부정어(아니 · 않 · 못 · 없)
    cut_number: bool = False    # 모든 출현 위치에서 숫자 표현 중간에서 시작하거나 끝남(예: "3천만원" → "천만원")
    text: str = ""              # 원문과 대조한 인용문(norm_quote, 바깥 따옴표 한 쌍을 뗐으면 뗀 것)


_WRAP_QUOTES = "\"'"


def _unwrap(q: str) -> str:
    """인용문 전체를 감싼 따옴표 한 쌍(norm_quote 뒤라 \" 또는 ')만 뗀다. 안쪽 글자는 그대로."""
    if len(q) >= 3 and q[0] in _WRAP_QUOTES and q[-1] == q[0]:
        return q[1:-1]
    return q


def match_quote(quote: str, chunk: LawChunk) -> QuoteMatch:
    q, src = norm_quote(quote), norm_quote(chunk.text)
    if q and q not in src:
        q = _unwrap(q)            # “…” 처럼 인용문 전체를 따옴표로 감싼 경우(12/10 이재혁 #6 리뷰 4)
    if not q or q not in src:
        return QuoteMatch(False)
    neg, num, n = True, True, 0
    i = src.find(q)
    while i != -1:
        n += 1
        before, after = src[i - 1:i] if i else "", src[i + len(q):]
        neg = neg and bool(_NEG_AFTER.match(after))
        num = num and bool((before.isdigit() and q[0] in _NUM_HEAD)
                           or (q[-1].isdigit() and after[:1] != "" and after[0] in _NUM_HEAD + ","))
        i = src.find(q, i + 1)
    return QuoteMatch(True, cut_negation=neg and n > 0, cut_number=num and n > 0, text=q)


def quote_in_chunk(quote: str, chunk: LawChunk) -> bool:
    """인용문이 조각 원문의 연속 구간인지(공백 · 줄바꿈 · 가운뎃점 · 따옴표 표기 차이만 허용).
    숫자 · 부정어 · 법률 용어가 바뀌면 거짓. 끊긴 인용(부정어 직전 · 숫자 중간)은 match_quote 로 따로 본다."""
    return match_quote(quote, chunk).found
