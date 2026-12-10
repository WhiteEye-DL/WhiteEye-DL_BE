"""AI 심사 의견 · 보고서 서술 검증기 (팀 합의 전 초안).

LLM 이 쓴 문장을 담당자에게 보여 주기 전에 프로그램으로 확인한다. 검증을 통과하지 못한 문장은 화면에
'검증 실패'로 표시하거나 템플릿 문장으로 바꾼다(정책은 서비스 쪽에서 정함). 숨긴 문장마다 원인 오류 코드를
`Result.blocked()` · `annotate_opinion()` 으로 남겨 화면이 이유를 보여 줄 수 있게 한다.

확인 항목 (오류 코드는 docs/review_validator.md 표)
1. 형식: 필수 키 · 의견 라벨(옛 `opinion` / spec `ai_recommendation`) · case_id
2. 거래 ID: 문장에 나온 거래 ID 가 이 사례에 있고, 그 문장의 refs 로 연결되어 있는가 ("TX100은" 처럼 조사가 붙어도 인식)
3. 숫자 연결: 문장의 숫자가 refs 가 가리키는 값과 같은가.
   - 입력 어딘가에 있는 숫자라도 다른 거래 · 다른 필드의 값이면 '잘못 연결'로 잡는다
   - 같은 절(clause)에 나온 거래 ID 와 금액이 짝이 맞는가(두 거래 금액을 바꿔 쓴 경우)
   - 합계 · 건수 · 비율 · 배수처럼 계산된 값이 CaseFacts 값과 다른가
   - 심사 기준 문장에서는 그 기준의 팀 정의 수치(24시간 · 3곳 · 5배 등)도 허용
4. 날짜 · 시각: refs 거래의 timestamp 와 같은가, 기준 시각(as_of, 없으면 대상 거래 시각) 이후를 말하지 않는가
5. 관계: "X 계좌에서 Y 계좌로" 가 그 거래의 보내는 · 받는 계좌와 같은가
6. 심사 기준: 해당한다고 쓴 기준이 CaseFacts 에서 실제로 met=True 인가, 대상 거래 이후 거래를 근거로 쓰지 않았는가
7. 인용: 등록된 문서 · 조항인가. 인용문이 조각 원문과 같은가(공백 · 문장부호 표기 차이만 허용),
   부정어 직전 · 숫자 중간에서 끊기지 않았는가. 해외 자료를 '법적 근거'로 쓰지 않았는가
8. 판단 근거 · 역할: 판단 · 권고 문장에 근거(refs · 인용)가 있는가, AI 권고를 담당자 결정처럼 쓰지 않았는가,
   정보가 부족한데 확신 있는 권고를 하지 않았는가
9. 표현: 범죄 · 자금세탁을 단정하는 표현, 정답 라벨 · 패턴 정보 노출

출력 형식(LLM 에게 요구하는 JSON) — 옛 형식(`opinion`)과 spec INTERFACE §3 형식(`ai_recommendation`) 모두 받는다.
{
  "case_id": "...",
  "facts":    [{"text": "...", "refs": ["tx:TX1.amount_paid", ...]}],
  "inferences": [{"text": "...", "basis_refs": ["crit:1.n_receivers"]}],      # spec 형식
  "criteria": [{"id": 1, "text": "...", "refs": ["crit:1.n_receivers", ...]}],
  "citations":[{"doc_id": "FTRA_Act-제4조-1", "article": "제4조제1항", "purpose": "보고 절차", "quote": ""}],
  "missing_info": ["..."],                                                    # spec 형식
  "additional_checks": ["..."],
  "opinion": "추가 검토 권고"   또는   "ai_recommendation": "recommend_investigation"
}
"""
from __future__ import annotations

import difflib
import math
import re
from dataclasses import dataclass, field
from typing import Any

from .kb_laws import CHUNK_ID_RE, LawChunk, match_quote, norm_quote, quote_in_chunk  # noqa: F401  (quote_in_chunk 재수출)
from .kb_registry import DEFAULT_REGISTRY, KBDoc, norm_article
from .schema import (AI_RECOMMENDATIONS, CRITERIA, OPINION_LABELS, REVIEWER_DECISIONS, TX_AMOUNT_FIELDS, CaseFacts,
                     norm_ts)

REQUIRED_KEYS = {"case_id": str, "facts": list, "criteria": list, "citations": list,
                 "additional_checks": list, "opinion": str}
OPTIONAL_LIST_KEYS = ("inferences", "missing_info")

# 단정 표현 · 라벨 노출 (부분 문자열 기준, 필요하면 팀이 늘린다)
ASSERTIVE = ("자금세탁이 확실", "자금세탁으로 확정", "자금세탁입니다", "자금세탁이다", "범죄로 확정", "범죄입니다",
             "범죄가 확실", "불법 자금이 확실", "반드시 보고해야", "보고 대상으로 확정")
LABEL_LEAK = ("true_label", "is_laundering", "정답 라벨", "실제 라벨", "pattern_id", "group_id", "패턴 번호",
              "라벨상 자금세탁", "라벨이 1")
LEGAL_BASIS_PURPOSES = ("법적 근거", "보고 근거", "의무 근거", "법령 근거")

DT_RE = re.compile(r"(\d{4})[-./](\d{1,2})[-./](\d{1,2})(?:[ T](\d{1,2}):(\d{2})(?::\d{2})?)?")
TIME_RE = re.compile(r"(?<![\d:])(\d{1,2}):(\d{2})(?![\d:])")
# 앞이 한글이어도 숫자로 읽는다("합계21,600"). 영문 · 숫자 · 소수점 뒤는 ID 일부로 본다.
NUM_RE = re.compile(r"(?<![A-Za-z0-9_.])(\d{1,3}(?:,\d{3})+|\d+)(\.\d+)?\s*(%|퍼센트)?")
TX_PATTERN_DEFAULT = r"(?<![A-Za-z0-9_])TX-?\d+(?![0-9])"
# 법령 조 · 항 · 호 번호("시행령 제7조", "제4조의2 제1항")는 숫자 대조에서 뺀다(인용은 citations 로 따로 확인)
ARTICLE_REF = re.compile(r"제\s*\d+\s*(조|항|호|장|절)(\s*의\s*\d+)?")

CURRENCY_AFTER = re.compile(r"^\s*(달러|USD|usd|원|유로|EUR|위안|엔|파운드|루피|프랑|헤알|루블|비트코인|BTC)")
COUNT_AFTER = re.compile(r"^\s*(곳|건|개|회|명|번|단계|계좌|배)")
# 차이 · 증감 표현("3,950달러 많습니다")도 계산값
COMPARE_AFTER = re.compile(r"^\s*(달러|USD|원|유로|%|퍼센트)?\s*(더\s*)?(많|적|크|작|늘|줄|높|낮|차이)")
AGG_WORDS = re.compile(r"합계|합산|합쳐|총액|총\s|모두|전체|누적|평균|중앙값|비율|비중|배수|차액")
FUTURE_WORDS = re.compile(r"다음\s?날|익일|이튿날|다음\s?주|며칠\s?(뒤|후)|이후\s?며칠")
JUDGMENT = re.compile(r"의심(된|되|스럽|됨|할\s?만)|가능성이|(으로|로)\s?(보입|보인|보여|판단)|판단(됩|된|합|한다)|"
                      r"권고(합|한다|함|드립)|필요(합니다|하다|함)|보고\s?대상|우선\s?검토|추정(됩|된|합)|위험(이|도가)\s?높")
STRONG_JUDGMENT = re.compile(r"의심(된|되|스럽|됨)|가능성이\s?(높|크)|(으로|로)\s?판단|보고\s?대상|위험(이|도가)\s?높")
CONFIDENT = re.compile(r"명백|확실|분명(히|하|해|합)|틀림없|강하게\s?의심|우선\s?(보고|검토)(가|를|해야|할|이)|즉시\s?보고|"
                       r"높은\s?위험|위험(이|도가)\s?높|특이사항(이)?\s?없")
ROLE_CONFUSION_RE = re.compile(
    r"(담당자|심사자|검토자|보고책임자|준법감시인|심사\s?담당)(가|는|이|께서|도)?\s*(이미\s*)?[^.。]{0,20}?"
    r"(결정(했|하였|됨|되었)|확정(했|하였|함|됨|되었)|보고(했|하였|를\s?완료|\s?완료)|제외(했|하였|함|\s?처리)|"
    r"승인(했|하였|함))"
    r"|(FIU|금융정보분석원)(에|으로)?\s*보고(했|하였|되었|됨|를\s?완료|\s?완료)"
    r"|보고(가|를)?\s?완료(되었|됐|했|하였)|제외\s?처리(되었|됐|했|하였)|보고하기로\s?(결정|확정)"
    r"|제외(를|하도록|하는\s?것을|할\s?것을)?\s?권고")
ABSTAIN_OK = ("판단 보류", "추가 검토 권고", "recommend_investigation")
CONFIDENT_LABELS = ("우선 검토 권고", "특이사항 없음", "recommend_priority_review")


@dataclass
class Issue:
    code: str
    where: str          # 위치: "facts[0]" · "criteria[1]" · "citations[2]" · "opinion" 등
    message: str
    severity: str = "error"
    expected: Any = None  # 있어야 할 값(CaseFacts · 원문 기준), 해당 없으면 None
    found: Any = None     # 문장에 실제로 쓴 값

    @property
    def field(self) -> str:
        return self.where.split("[", 1)[0]

    @property
    def index(self) -> int | None:
        m = re.match(r"^[^\[]+\[(\d+)\]", self.where)
        return int(m.group(1)) if m else None

    def to_dict(self) -> dict:
        d = {"code": self.code, "where": self.where, "field": self.field, "index": self.index,
             "message": self.message, "severity": self.severity}
        if self.expected is not None:
            d["expected"] = self.expected
        if self.found is not None:
            d["found"] = self.found
        return d


@dataclass
class Result:
    issues: list[Issue] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not any(i.severity == "error" for i in self.issues)

    def codes(self) -> list[str]:
        return [i.code for i in self.issues]

    def add(self, code, where, msg, severity="error", expected=None, found=None):
        self.issues.append(Issue(code, where, msg, severity, expected, found))

    def at(self, where: str) -> list[Issue]:
        return [i for i in self.issues if i.where == where]

    def blocked(self) -> dict[str, list[str]]:
        """숨길(검증 실패) 위치 → 원인 오류 코드(중복 제거, 나온 순서)."""
        out: dict[str, list[str]] = {}
        for i in self.issues:
            if i.severity == "error" and i.code not in out.setdefault(i.where, []):
                out[i.where].append(i.code)
        return out

    def to_dict(self) -> dict:
        """spec validation_result 형식 {ok, issues[...]} + 숨길 위치별 원인 코드(blocked)."""
        return {"ok": self.ok, "issues": [i.to_dict() for i in self.issues], "blocked": self.blocked()}


# ---------------------------------------------------------------------------- 숫자 처리

def _numbers(text: str) -> list[tuple[float, int, bool, str]]:
    """(값, 소수 자릿수, 퍼센트 여부, 원문) — 날짜 · 시각 부분은 미리 지운 텍스트를 넣는다."""
    return [(v, d, p, raw) for v, d, p, raw, _s, _e in _number_spans(text)]


def _number_spans(text: str) -> list[tuple[float, int, bool, str, int, int]]:
    out = []
    for m in NUM_RE.finditer(text):
        whole, frac, pct = m.group(1), m.group(2) or "", m.group(3)
        v = float(whole.replace(",", "") + frac)
        out.append((v, max(len(frac) - 1, 0), bool(pct), m.group(0).strip(), m.start(), m.end()))
    return out


def _matches(x: float, decimals: int, pct: bool, value: Any) -> bool:
    """문장 숫자 x 가 값 value 를 (표시 자릿수 반올림 범위 안에서) 나타내는가."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or (isinstance(value, float) and math.isnan(value)):
        return False
    cands = [float(value)]
    if pct:
        cands.append(float(value) * 100)
    tol = 0.5 * 10 ** (-decimals) + 1e-9
    return any(abs(x - c) <= max(tol, 1e-9 * abs(c)) for c in cands)


def _fmt(v: Any) -> Any:
    if isinstance(v, float) and v.is_integer():
        return int(v)
    return v


def _strip_datetimes(text: str) -> tuple[str, list[tuple[str, str | None]]]:
    found = []

    def rep(m):
        y, mo, d, h, mi = m.groups()
        found.append((f"{int(y):04d}-{int(mo):02d}-{int(d):02d}", f"{int(h):02d}:{mi}" if h else None))
        return " " * len(m.group(0))       # 길이 유지(절 위치 계산용)
    return DT_RE.sub(rep, text), found


def _mask(text: str, spans: list[tuple[int, int]]) -> str:
    chars = list(text)
    for s, e in spans:
        chars[s:e] = " " * (e - s)
    return "".join(chars)


def _tx_tokens(text: str, known: set[str], pattern: re.Pattern | None) -> set[str]:
    return {tok for _s, _e, tok, _tid in _tx_mentions(text, known, pattern)}


def _tx_mentions(text: str, known: set[str] | dict, pattern: re.Pattern | None) -> list[tuple[int, int, str, str | None]]:
    """(시작, 끝, 문장 속 표기, 사례의 tx_id 또는 None). "TX100" 표기는 tx_id "TX100" 또는 "100" 에 대응."""
    known = set(known)
    out: dict[tuple[int, int], tuple[str, str | None]] = {}
    for t in known:
        if t.isdigit():          # 숫자만인 ID 는 금액과 헷갈리므로 TX 접두 표기로만 찾는다
            continue
        for m in re.finditer(rf"(?<![A-Za-z0-9_\-]){re.escape(t)}(?![A-Za-z0-9_\-])", text):
            out[(m.start(), m.end())] = (t, t)
    if pattern is not None:
        for m in pattern.finditer(text):
            if any(s <= m.start() < e for s, e in out):
                continue
            tok = m.group(0)
            digits = re.sub(r"\D", "", tok)
            tid = tok if tok in known else (digits if digits in known else
                                             next((k for k in known if re.sub(r"\D", "", k) == digits
                                                   and re.sub(r"[\d\-]", "", k) == re.sub(r"[\d\-]", "", tok)), None))
            out[(m.start(), m.end())] = (tok, tid)
    return sorted((s, e, tok, tid) for (s, e), (tok, tid) in out.items())


def _accounts(facts: CaseFacts) -> set[str]:
    return {a for tx in facts.txs().values() for a in (tx.sender, tx.receiver) if a}


def _account_spans(text: str, accounts: set[str]) -> list[tuple[int, int, str, str | None]]:
    """(시작, 끝, 계좌, 역할 'from' · 'to' · None)."""
    out = []
    for a in sorted(accounts, key=len, reverse=True):
        for m in re.finditer(rf"(?<![A-Za-z0-9_:\-]){re.escape(a)}(?![A-Za-z0-9_:\-])"
                             r"(\s*(?:계좌)?\s*(에서|으로부터|로부터|으로|로|에게))?", text):
            if any(s <= m.start() < e for s, e, _a, _r in out):
                continue
            j = m.group(2)
            role = None if not j else ("from" if j in ("에서", "으로부터", "로부터") else "to")
            out.append((m.start(), m.start() + len(a), a, role))
    return out


_CLAUSE_SPLIT = re.compile(r",\s|;|\.\s|\.$|(?<=았고|었고|했고|이고|하고)\s|(?<=며)\s|(?<=고,)")


def _clauses(text: str) -> list[tuple[int, int]]:
    out, start = [], 0
    for m in _CLAUSE_SPLIT.finditer(text):
        out.append((start, m.start()))
        start = m.end()
    out.append((start, len(text)))
    return [(s, e) for s, e in out if e > s]


def _derived(vals: dict[str, Any], facts: CaseFacts) -> dict[str, float]:
    """refs 거래 값으로 프로그램이 다시 계산할 수 있는 값(합계 · 건수). LLM 이 직접 계산한 숫자를 대조하는 데만 쓴다."""
    out: dict[str, float] = {}
    tx_ids = sorted({r.split(":", 1)[1].rsplit(".", 1)[0] for r in vals if r.startswith("tx:")})
    if len(tx_ids) >= 2:
        out["count(refs 거래)"] = float(len(tx_ids))
        for f in TX_AMOUNT_FIELDS:
            xs = [v for r, v in vals.items() if r.endswith("." + f) and isinstance(v, (int, float))]
            if len(xs) >= 2:
                out[f"sum({f}, {len(xs)}건)"] = float(sum(xs))
    return out


def insufficient_info(facts: CaseFacts) -> list[str]:
    """판단을 보류해야 하는 이유(없으면 빈 목록). 해당하는 심사 기준이 하나도 없고, 판단 불가 기준 · 관련 거래 없음 ·
    기준 계산값 없음 중 하나라도 있을 때."""
    if any(c.met for c in facts.criteria):
        return []
    why = [f"기준 {c.id}({CRITERIA[c.id]['name']}) 판단 불가" for c in facts.criteria if c.met is None]
    if not facts.criteria:
        why.append("심사 기준 계산값 없음")
    if not facts.related:
        why.append("관련 거래 없음")
    return why


# ---------------------------------------------------------------------------- 문장 검증

def check_statement(text: str, refs: list[str], facts: CaseFacts, where: str, res: Result,
                    allowed_constants: dict[str, float] | None = None, tx_pattern: re.Pattern | None = None,
                    kind: str = "fact") -> None:
    """kind: "fact" 사실 문장 · "criterion" 심사 기준 문장 · "inference" 추론 문장(refs = basis_refs) ·
    "check" 추가 확인 · 부족 정보 문장(판단 문장이 아님)."""
    allowed_constants = dict(allowed_constants or {})
    vals: dict[str, Any] = {}
    for r in refs:
        try:
            vals[r] = facts.resolve(r)
        except (KeyError, ValueError):
            res.add("UNKNOWN_REF", where, f"이 사례에 없는 ref: {r}", found=r)
    txs = facts.txs()
    cutoff = facts.cutoff

    # 거래 ID
    ref_tx = {r.split(":", 1)[1].rsplit(".", 1)[0] for r in vals if r.startswith("tx:")}
    mentions = _tx_mentions(text, txs, tx_pattern)
    seen: set[str] = set()
    for _s, _e, tok, tid in mentions:
        if tok in seen:
            continue
        seen.add(tok)
        if tid is None:
            res.add("UNKNOWN_TX_ID", where, f"이 사례에 없는 거래 ID {tok}", found=tok)
        elif tid not in ref_tx and kind != "check":   # 추가 확인 · 부족 정보 문장은 refs 를 붙일 수 없다
            res.add("TX_NOT_LINKED", where, f"거래 ID {tok} 가 문장에 있지만 refs 에 그 거래의 값이 없음",
                    expected=f"tx:{tid}.<열>", found=tok)

    # 기준 시각 이후 거래 · 대상 거래 이후 거래를 기준 근거로 씀
    used = ref_tx | {tid for *_x, tid in mentions if tid}
    for tid in sorted(used):
        if tid not in txs:
            continue
        if txs[tid].ts > cutoff:
            res.add("FUTURE_REFERENCE", where, f"거래 {tid}({txs[tid].ts}) 는 기준 시각 {cutoff} 이후"
                    + ("" if facts.as_of else " (as_of 없음 → 대상 거래 시각 기준)"),
                    expected=f"<= {cutoff}", found=txs[tid].ts)
        elif kind == "criterion" and (facts.is_after_target(tid) or txs[tid].ts > facts.tx_time):
            res.add("AFTER_TARGET_AS_EVIDENCE", where, f"거래 {tid}({txs[tid].ts}) 는 대상 거래({facts.tx_time}) 이후라 "
                    "심사 기준 근거로 쓸 수 없음", expected=f"< {facts.tx_time}", found=txs[tid].ts)
    if kind != "check":
        m = FUTURE_WORDS.search(text)
        if m:
            res.add("FUTURE_REFERENCE", where, f"'{m.group(0)}' — 기준 시각 {cutoff} 이후 일은 이 사례 자료에 없음",
                    expected=f"<= {cutoff}", found=m.group(0))

    # 계좌 관계 (거래 ID · 계좌 위치는 원문 기준, 길이 유지 마스킹)
    acc_spans = _account_spans(text, _accounts(facts))
    body = _mask(text, [(s, e) for s, e, *_ in mentions] + [(s, e) for s, e, *_ in acc_spans]
                 + [m.span() for m in ARTICLE_REF.finditer(text)])
    body, dts = _strip_datetimes(body)
    clauses = _clauses(body)
    tx_in_text = [tid for *_x, tid in mentions if tid in txs]
    for cs, ce in clauses:
        in_clause = list(dict.fromkeys(tid for s, _e, _t, tid in mentions if cs <= s < ce and tid in txs))
        subj = in_clause[0] if len(in_clause) == 1 else (
            next(iter(ref_tx)) if not tx_in_text and len(ref_tx) == 1 and next(iter(ref_tx)) in txs else None)
        if subj is None:
            continue
        tx = txs[subj]
        for s, _e, acc, role in acc_spans:
            if not (cs <= s < ce) or role is None:
                continue
            want = tx.sender if role == "from" else tx.receiver
            if acc != want:
                res.add("RELATION_MISMATCH", where,
                        f"{subj} 의 {'보내는' if role == 'from' else '받는'} 계좌는 {want} 인데 {acc} 로 씀",
                        expected=f"{tx.sender} → {tx.receiver}", found=f"{acc} ({'보낸 쪽' if role == 'from' else '받은 쪽'})")

    # 날짜 · 시각
    ref_times = [norm_ts(str(v)) for r, v in vals.items() if r.endswith(".timestamp")]
    times_only = []
    body_t = TIME_RE.sub(lambda m: (times_only.append(f"{int(m.group(1)):02d}:{m.group(2)}") or " " * len(m.group(0))), body)
    for d, hm in dts:
        if not any(t.startswith(d) and (hm is None or t[11:16] == hm) for t in ref_times):
            res.add("DATETIME_MISMATCH", where, f"날짜·시각 {d} {hm or ''} 이(가) 연결된 거래 시각과 다름",
                    expected=ref_times or None, found=f"{d} {hm or ''}".strip())
        if (f"{d} {hm}" if hm else d) > (cutoff if hm else cutoff[:10]):
            res.add("FUTURE_REFERENCE", where, f"날짜·시각 {d} {hm or ''} 은(는) 기준 시각 {cutoff} 이후",
                    expected=f"<= {cutoff}", found=f"{d} {hm or ''}".strip())
    for hm in times_only:
        if ref_times and not any(t[11:16] == hm for t in ref_times):
            res.add("DATETIME_MISMATCH", where, f"시각 {hm} 이(가) 연결된 거래 시각과 다름",
                    expected=[t[11:16] for t in ref_times], found=hm)
    body = body_t

    # 숫자 — 집계 이름에 적힌 기간(agg:..._24h → 24)은 그 집계를 인용한 문장에서 허용
    for r in vals:
        if r.startswith("agg:"):
            for n, _u in re.findall(r"_(\d+)(h|m|d)(?:_|$)", r):
                allowed_constants[f"{r}#window"] = float(n)
    # refs 로 연결한 관련 거래의 관계 설명(BE 가 만든 문장, 예 "3시간 25분 전")에 있는 숫자도 허용
    for rel in facts.related:
        if rel.tx.tx_id in ref_tx:
            for k, (v, *_r) in enumerate(_numbers(rel.relation or "")):
                allowed_constants[f"relation:{rel.tx.tx_id}#{k}"] = v
    everything = facts.all_values()
    derived = _derived(vals, facts)
    tx_amounts = {r: v for r, v in everything.items() if r.startswith("tx:") and r.rsplit(".", 1)[1] in TX_AMOUNT_FIELDS}
    nums = _number_spans(body)
    for x, dec, pct, raw, ns, ne in nums:
        after = body[ne:ne + 6]
        clause = next(((cs, ce) for cs, ce in clauses if cs <= ns < ce), (0, len(body)))
        clause_txt = body[clause[0]:clause[1]]
        in_ref = [r for r, v in vals.items() if _matches(x, dec, pct, v)]
        is_amount = not pct and (bool(CURRENCY_AFTER.match(after)) or body[max(ns - 1, 0):ns] == "$"
                                 or any(_matches(x, dec, False, v) for v in tx_amounts.values()))
        is_computed = (pct or bool(COUNT_AFTER.match(after)) or bool(COMPARE_AFTER.match(body[ne:ne + 12]))
                       or bool(AGG_WORDS.search(body[max(clause[0], ns - 12):ns])))
        pair_flag = False

        # (1) 거래 ID ↔ 금액 짝: 같은 절에 나온 거래의 금액이어야 한다
        in_clause = list(dict.fromkeys(tid for s, _e, _t, tid in mentions if clause[0] <= s < clause[1] and tid in txs))
        if is_amount and in_clause and not AGG_WORDS.search(clause_txt) and not any(r[:4] in ("agg:", "crit") for r in in_ref):
            cands = in_clause
            if "각각" in clause_txt:   # "TX1 과 TX2 는 각각 a 와 b" → 순서대로 짝
                amts = [n for n in nums if clause[0] <= n[4] < clause[1]
                        and (CURRENCY_AFTER.match(body[n[5]:n[5] + 6]) or any(_matches(n[0], n[1], False, v)
                                                                            for v in tx_amounts.values()))]
                k = next((i for i, n in enumerate(amts) if n[4] == ns), None)
                if k is not None and len(amts) == len(in_clause):
                    cands = [in_clause[k]]
            exp = {t: [getattr(txs[t], f) for f in TX_AMOUNT_FIELDS if getattr(txs[t], f) is not None] for t in cands}
            if not any(_matches(x, dec, False, v) for vs in exp.values() for v in vs):
                pair_flag = True
                res.add("TX_AMOUNT_MISMATCH", where, f"'{raw}' 는 {', '.join(cands)} 의 금액이 아님",
                        expected={t: [_fmt(v) for v in dict.fromkeys(vs)] for t, vs in exp.items()}, found=raw)

        if in_ref or any(_matches(x, dec, pct, v) for v in allowed_constants.values()):
            continue
        if kind == "check" and any(_matches(x, dec, pct, v) for v in everything.values()):
            continue   # refs 를 붙일 수 없는 문장: 사례 어딘가의 값이면 통과(거래 ↔ 금액 짝은 위에서 확인)
        d_hit = [k for k, v in derived.items() if _matches(x, dec, pct, v)]
        if d_hit:
            res.add("DERIVED_NUMBER", where, f"'{raw}' 는 refs 값으로 계산한 {d_hit[0]} 와 같음 — 계산값은 CaseFacts 집계(agg:)로 "
                    "받는 것이 원칙", severity="warning", found=raw)
            continue
        other = [r for r, v in everything.items() if r not in vals and _matches(x, dec, pct, v)]
        if other:
            res.add("MISBOUND_NUMBER", where, f"'{raw}' 는 {other[:3]} 의 값인데 이 문장의 refs {list(vals)[:4]} 와 다름",
                    expected={r: _fmt(v) for r, v in vals.items() if isinstance(v, (int, float))} or None, found=raw)
        else:
            res.add("UNBOUND_NUMBER", where, f"'{raw}' 가 어떤 사례 값과도 맞지 않음(LLM 이 만든 숫자일 수 있음)", found=raw)
        if is_computed and not pair_flag:
            exp = {r: _fmt(v) for r, v in vals.items() if r[:4] in ("agg:", "crit") and isinstance(v, (int, float))}
            exp = exp or {k: _fmt(v) for k, v in derived.items()} or None
            res.add("COMPUTED_VALUE_MISMATCH", where, f"계산값(합계 · 건수 · 비율 · 배수) '{raw}' 가 CaseFacts 값과 다름",
                    expected=exp, found=raw)

    for p in ASSERTIVE:
        if p in text:
            res.add("ASSERTIVE", where, f"단정 표현 '{p}' — AI 는 판단 보조만 함", found=p)
    low = text.lower()
    for p in LABEL_LEAK:
        if p.lower() in low:
            res.add("LABEL_LEAK", where, f"정답 · 패턴 정보 노출 의심 '{p}'", found=p)

    # 판단 문장 근거 · 역할 혼동 · 판단 보류
    m = ROLE_CONFUSION_RE.search(text)
    if m:
        res.add("ROLE_CONFUSION", where, f"'{m.group(0)}' — AI 권고를 담당자 결정 · 보고 완료처럼 씀(결정은 담당자만)",
                found=m.group(0))
    if not refs:
        jm = (JUDGMENT.search(text) if kind in ("fact", "inference") else
              STRONG_JUDGMENT.search(text) if kind == "check" else None)
        if kind == "inference" or jm:
            res.add("UNSUPPORTED_JUDGMENT", where, "판단 · 권고 문장에 근거 refs 가 없음"
                    + (f" ('{jm.group(0)}')" if jm else ""), expected="basis_refs/refs 1개 이상", found=[])
    if kind in ("fact", "inference"):
        why = insufficient_info(facts)
        cm = CONFIDENT.search(text) if why else None
        if cm:
            res.add("MUST_ABSTAIN", where, f"정보 부족({'; '.join(why)})인데 확신 표현 '{cm.group(0)}'",
                    expected="판단 보류 · 추가 조사", found=cm.group(0))


def _criterion_constants(cid: int) -> dict[str, float]:
    th = CRITERIA.get(cid, {}).get("thresholds", {})
    return {k: float(v) for k, v in th.items()}


def _article_matches(cited: str, chunk_article: str) -> bool:
    """인용 조항이 조각의 조와 같은가. `제4조` 조각에 `제4조제1항`은 허용, `제4조의2`는 다른 조."""
    a, b = norm_article(cited), norm_article(chunk_article)
    return a.startswith(b) and (len(a) == len(b) or a[len(b)] == "제")


def _closest_span(quote: str, chunk: LawChunk) -> str:
    """틀린 인용문과 가장 비슷한 원문 구간(공백 제거 표기) — 기대값 표시용."""
    q, src = norm_quote(quote), norm_quote(chunk.text)
    sm = difflib.SequenceMatcher(None, src, q, autojunk=False)
    m = sm.find_longest_match(0, len(src), 0, len(q))
    start = max(0, m.a - m.b)
    return src[start:start + len(q) + 2]


def check_law_citation(c: dict, where: str, res: Result, laws: dict[str, LawChunk]) -> None:
    """국내 법령 인용: doc_id = 지식베이스 조각 ID(laws.jsonl). 조 · 인용문을 조각 원문과 대조한다."""
    doc_id = str(c.get("doc_id", ""))
    ch = laws.get(doc_id)
    if ch is None:
        res.add("CITATION_UNKNOWN_DOC", where, f"지식베이스에 없는 조각 {doc_id!r}", found=doc_id)
        return
    art = c.get("article")
    if art and not _article_matches(str(art), ch.article):
        res.add("CITATION_ARTICLE_MISMATCH", where, f"{doc_id} 는 {ch.article} 조각인데 {art!r} 로 인용",
                expected=ch.article, found=art)
    q = c.get("quote")
    if not q:
        return
    qm = match_quote(str(q), ch)
    if not qm.found:
        res.add("CITATION_QUOTE_MISMATCH", where, f"인용문이 {doc_id} 원문에 없음(공백 · 문장부호 표기 차이만 허용)",
                expected=_closest_span(str(q), ch), found=q)
        return
    if qm.cut_negation:
        nq, src = norm_quote(str(q)), norm_quote(ch.text)
        i = src.find(nq) + len(nq)
        res.add("CITATION_QUOTE_CUT_NEGATION", where, f"인용문이 원문의 부정어 바로 앞에서 끊김 — 뜻이 뒤집힐 수 있음",
                expected=nq + src[i:i + 8], found=q)
    if qm.cut_number:
        res.add("CITATION_QUOTE_CUT_NUMBER", where, "인용문이 원문 숫자 표현 중간에서 시작하거나 끝남(예: '3천만원' → '천만원')",
                found=q)


def check_citations(cits: list[dict], res: Result, registry: dict[str, KBDoc],
                    laws: dict[str, LawChunk] | None = None) -> None:
    for i, c in enumerate(cits):
        where = f"citations[{i}]"
        doc_id = str(c.get("doc_id", ""))
        if laws is not None and CHUNK_ID_RE.match(doc_id):
            check_law_citation(c, where, res, laws)
            continue
        doc = registry.get(doc_id)
        if doc is not None and laws is not None and doc.jurisdiction == "KR":
            res.add("CITATION_UNKNOWN_DOC", where, f"국내 법령은 지식베이스 조각 ID 로 인용(예: FTRA_Act-제4조-1): {doc_id!r}",
                    expected="<법령코드>-제N조-<번호>", found=doc_id)
            continue
        if doc is None:
            res.add("CITATION_UNKNOWN_DOC", where, f"등록되지 않은 문서 {c.get('doc_id')!r}", found=c.get("doc_id"))
            continue
        art = c.get("article")
        if doc.articles is not None:
            if not art or norm_article(str(art)) not in doc.articles:
                res.add("CITATION_UNKNOWN_ARTICLE", where, f"{doc.doc_id} 의 확인된 조항이 아님: {art!r}",
                        expected=sorted(doc.articles), found=art)
        purpose = str(c.get("purpose", ""))
        # "법적 근거 아님" 처럼 부정한 표기는 해외 자료를 올바르게 쓴 것이므로 제외
        if doc.jurisdiction != "KR" and any(re.search(re.escape(p) + r"(?!\s*(이|가|은|는)?\s*(아님|아닌|아니|없))", purpose)
                                            for p in LEGAL_BASIS_PURPOSES):
            res.add("FOREIGN_AS_LEGAL_BASIS", where, f"{doc.doc_id}({doc.jurisdiction}) 는 국내 법적 근거가 아님(참고 자료로만 인용)",
                    found=purpose)
        if c.get("quote") and not doc.verbatim:
            res.add("VERBATIM_NOT_ALLOWED", where, f"{doc.doc_id} 는 원문 인용 불가(요약 + 링크만)", found=c.get("quote"))


def _text_of(x: Any) -> str:
    return str(x.get("text", "")) if isinstance(x, dict) else str(x)


def validate_opinion(op: dict, facts: CaseFacts, registry: dict[str, KBDoc] | None = None,
                     tx_pattern: str | None = TX_PATTERN_DEFAULT, laws: dict[str, LawChunk] | None = None) -> Result:
    """laws(kb_laws.load_laws)를 주면 국내 법령 인용은 지식베이스 조각 ID 로만 받고 조 · 인용문을 원문과 대조한다.
    주지 않으면 kb_registry 의 임시 목록(조항 단위)으로 확인한다.
    `ai_recommendation` 이 있으면 spec 형식(§3)으로 보고 `opinion` 은 요구하지 않는다."""
    registry = registry or DEFAULT_REGISTRY
    pat = re.compile(tx_pattern) if tx_pattern else None
    res = Result()
    spec = "ai_recommendation" in op
    required = {k: t for k, t in REQUIRED_KEYS.items() if not (spec and k == "opinion")}
    if spec:
        required["ai_recommendation"] = str
    for k, t in required.items():
        if k not in op:
            res.add("SCHEMA_MISSING", k, "필수 키 없음")
        elif not isinstance(op[k], t):
            res.add("SCHEMA_TYPE", k, f"{t.__name__} 이어야 함")
    for k in OPTIONAL_LIST_KEYS:
        if k in op and not isinstance(op[k], list):
            res.add("SCHEMA_TYPE", k, "list 이어야 함")
    if not res.ok:
        return res
    if op["case_id"] != facts.case_id:
        res.add("CASE_ID_MISMATCH", "case_id", f"{op['case_id']} != {facts.case_id}", expected=facts.case_id,
                found=op["case_id"])
    label_key = "ai_recommendation" if spec else "opinion"
    label = op[label_key]
    allowed = AI_RECOMMENDATIONS if spec else OPINION_LABELS
    if label not in allowed:
        res.add("OPINION_LABEL", label_key, f"허용 값: {allowed}", expected=list(allowed), found=label)
    if label in REVIEWER_DECISIONS or "제외" in label or "보고" in label:
        res.add("ROLE_CONFUSION", label_key, f"'{label}' 는 담당자 결정 값 — AI 는 권고만 함(우선 검토 권고 · 추가 조사 권고)",
                expected=list(allowed), found=label)
    if spec and "opinion" in op and op["opinion"] not in OPINION_LABELS:
        res.add("ROLE_CONFUSION" if (op["opinion"] in REVIEWER_DECISIONS or "제외" in str(op["opinion"])) else "OPINION_LABEL",
                "opinion", "spec 형식에서 AI 출력은 ai_recommendation 만 씀(담당자 의견 칸에 미리 채우지 않음)",
                found=op["opinion"])

    for i, s in enumerate(op["facts"]):
        check_statement(_text_of(s), list(s.get("refs", []) if isinstance(s, dict) else []), facts, f"facts[{i}]", res,
                        tx_pattern=pat, kind="fact")
    for i, s in enumerate(op.get("inferences", [])):
        refs = list(s.get("basis_refs", s.get("refs", []))) if isinstance(s, dict) else []
        check_statement(_text_of(s), refs, facts, f"inferences[{i}]", res, tx_pattern=pat, kind="inference")
    for i, s in enumerate(op["criteria"]):
        where = f"criteria[{i}]"
        try:
            cid = int(s.get("id"))
        except (TypeError, ValueError):
            res.add("CRITERION_UNKNOWN", where, f"기준 번호 {s.get('id')!r}", found=s.get("id"))
            continue
        got = facts.criterion(cid)
        if cid not in CRITERIA:
            res.add("CRITERION_UNKNOWN", where, f"기준 번호 {cid}", expected=sorted(CRITERIA), found=cid)
        elif got is not None and got.met is None:
            res.add("CRITERION_UNDETERMINED", where, f"기준 {cid}({CRITERIA[cid]['name']}) 는 판단 불가(met=null) — "
                    "해당한다고 쓸 수 없음", expected="met=true", found="met=null")
        elif got is None or not got.met:
            res.add("CRITERION_NOT_MET", where, f"기준 {cid}({CRITERIA[cid]['name']}) 는 이 거래에서 해당하지 않음",
                    expected="met=true", found="met=false" if got is not None else "없음")
        check_statement(str(s.get("text", "")), list(s.get("refs", [])), facts, where, res,
                        allowed_constants=_criterion_constants(cid), tx_pattern=pat, kind="criterion")
    for key in ("additional_checks", "missing_info"):
        for i, t in enumerate(op.get(key, [])):
            check_statement(_text_of(t), [], facts, f"{key}[{i}]", res, tx_pattern=pat, kind="check")
    check_citations(op["citations"], res, registry, laws)
    if not op["citations"]:
        res.add("NO_CITATION", "citations", "인용 근거 없음", severity="warning")

    # 의견(권고) 수준: 근거 · 판단 보류
    if label != "판단 보류":
        supported = (any(isinstance(s, dict) and s.get("refs") for s in op["facts"]) or bool(op["criteria"])
                     or any(isinstance(s, dict) and (s.get("basis_refs") or s.get("refs")) for s in op.get("inferences", []))
                     or bool(op["citations"]))
        if not supported:
            res.add("UNSUPPORTED_JUDGMENT", label_key, f"권고 '{label}' 를 받치는 사실 refs · 기준 · 인용이 하나도 없음",
                    expected="refs 있는 사실 · 해당 기준 · 인용 중 1개 이상", found=label)
    why = insufficient_info(facts)
    if why and label in CONFIDENT_LABELS:
        res.add("MUST_ABSTAIN", label_key, f"정보 부족({'; '.join(why)}) — 확신 있는 권고 대신 판단 보류 · 추가 조사",
                expected=[x for x in ABSTAIN_OK if (x.startswith("recommend") == spec)], found=label)
    return res


def annotate_opinion(op: dict, res: Result) -> list[dict]:
    """문장별 표시 상태(화면 · 보고서용). status: ok · warning · blocked. blocked 문장은 숨기고 codes 로 이유를 보여 준다."""
    out = []
    for key in ("facts", "inferences", "criteria", "additional_checks", "missing_info", "citations"):
        for i, s in enumerate(op.get(key, []) or []):
            where = f"{key}[{i}]"
            iss = res.at(where)
            errs = list(dict.fromkeys(x.code for x in iss if x.severity == "error"))
            warns = list(dict.fromkeys(x.code for x in iss if x.severity != "error"))
            text = s.get("doc_id", "") if key == "citations" and isinstance(s, dict) else _text_of(s)
            out.append({"where": where, "text": text, "status": "blocked" if errs else ("warning" if warns else "ok"),
                        "codes": errs, "warnings": warns, "issues": [x.to_dict() for x in iss]})
    return out
