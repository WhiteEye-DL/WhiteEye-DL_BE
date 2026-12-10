"""모의 의심거래 보고서 초안 채점 — 고정 템플릿 · LLM 초안(검색 없음) · RAG 초안을 같은 사례에서 비교하기 위한 지표.

설계: docs/report_draft_study.md. 이 모듈은 초안을 **만들지 않는다**(생성은 RAG 담당 · Claude Code 하위 에이전트).
초안 안의 금액 · 합계 · 건수는 CaseFacts(프로그램 계산값)와 대조만 한다. LLM 계산값을 정답으로 쓰지 않는다.

모의 양식이며 금융정보분석원 공식 서식(보고감독규정 별지 제1호)이 아니다.

score_report_draft(draft, facts, laws=None) -> dict
- draft: 마크다운 · 평문 문자열, build_report() 결과 dict, 또는 {"sections": {...}, "narrative": [...], "citations": [...]} dict
- 지표
  required_items  시행령 제7조 제1항 순서 6항목(보고기관 · 거래 일자 · 장소 · 상대방 · 거래 내용 · 의심 근거 · 분석 참고) 유무 · 순서
  disclaimer      "모의" 고지 문구 유무
  amounts / dates 금액 · 날짜 정확도(틀린 수 / 전체 수)
  relations       보내는 · 받는 계좌 관계 서술 정확도
  citations       법령 인용 일치율(지식베이스 조각 ID · 원문 대조), 조각 ID 없는 법령 언급 수
  unverified_claims  검증 실패 문장 + 확인 안 된 법령 언급 + 실패 인용 수
  must_fix        담당자가 고쳐야 할 항목 목록
"""
from __future__ import annotations

import re
from typing import Any

from .kb_laws import LawChunk
from .kb_registry import DEFAULT_REGISTRY, KBDoc
from .report import to_markdown
from .schema import CRITERIA, CaseFacts
from .validate import (CHUNK_ID_RE, CURRENCY_AFTER, DT_RE, TIME_RE, Result, _account_spans, _accounts,
                       _number_spans, check_citations, check_statement)

# 시행령 제7조 제1항 기재 사항 순서(모의 양식 항목 이름)
REQUIRED_ITEMS = (
    ("보고기관", re.compile(r"보고\s*기관|(?<![가-힣])기관(?![가-힣])|금융회사|\binstitution")),
    ("거래 일자 · 장소", re.compile(r"일자|일시|장소|date_place")),
    ("상대방", re.compile(r"상대방|counterparty")),
    ("거래 내용", re.compile(r"거래\s*[·・ㆍ]?\s*내용|\d_transaction")),
    ("의심 근거", re.compile(r"의심.{0,10}근거|suspicion_basis")),
    ("분석 참고", re.compile(r"분석.{0,8}(참고|필요)|analysis_notes")),
)   # 영문 키는 spec report_draft.schema.json sections 이름
HEADING = re.compile(r"^\s*(#{1,6}\s|\d\s*[.)]\s|\d\s+\S|[①②③④⑤⑥]\s*)")
META_LINE = re.compile(r"^\s*(>|작성자|검토자|case_id|검증\s*:|- [A-Z_]+ @ )")
LAW_MENTION = re.compile(r"(특정금융정보법|특금법|시행령|감독규정|업무규정)[^.\n]{0,12}?제\s*\d+\s*조")
CHUNK_IN_TEXT = re.compile(r"(FTRA_Act|FTRA_Enf|FTRA_Rep|AML_CFT)-제\d+조(?:의\d+)?-\d+")
QUOTE_IN_TEXT = re.compile(r"[“\"「『]([^”\"」』]{2,})[”\"」』]")
KV_FROM = re.compile(r"(송금|보내는|보낸|출금)\s*계좌\s*[:：]\s*([^\s,()]+)")
KV_TO = re.compile(r"(수취|받는|받은|입금)\s*계좌\s*[:：]\s*([^\s,()]+)")
AMOUNT_WORD = re.compile(r"금액|amount", re.I)
# 모의 양식 고지: "모의 양식" · "공식 서식이 아님" · "실제 FIU 보고 양식 아님" 중 하나
DISCLAIMER_RE = re.compile(r"모의\s*(양식|보고서)|공식\s*서식이\s*아니|공식\s*서식\s*아님|FIU\s*보고\s*양식\s*아님")
SENT_SPLIT = re.compile(r"(?<=[.!?。])\s+(?=\S)")


def _to_text(draft: Any) -> tuple[str, list[dict], list[dict]]:
    """(본문 텍스트, refs 붙은 서술 목록, 인용 목록)."""
    if isinstance(draft, str):
        return draft, [], []
    if not isinstance(draft, dict):
        raise TypeError("draft 는 str 또는 dict")
    if "5_의심_근거" in draft:                      # build_report() 결과
        return to_markdown(draft), [], list(draft.get("citations", []))
    lines = []
    if draft.get("disclaimer"):
        lines.append(f"> {draft['disclaimer']}")
    for key, val in (draft.get("sections") or {}).items():
        lines.append(f"## {key}")
        if isinstance(val, dict):
            for k, v in val.items():
                if k == "narrative":
                    continue
                lines.append(f"- {k}: {v}")
        elif isinstance(val, list):
            lines += [f"- {v}" for v in val]
        else:
            lines.append(str(val))
    narrative = [n for n in (draft.get("narrative") or []) if isinstance(n, dict)]
    sec5 = (draft.get("sections") or {}).get("5_suspicion_basis") or {}
    if isinstance(sec5, dict):
        narrative += [n for n in sec5.get("narrative", []) if isinstance(n, dict)]
    return "\n".join(lines), narrative, list(draft.get("citations", []))


def _tx_pattern(facts: CaseFacts) -> re.Pattern:
    ids = sorted(facts.txs(), key=len, reverse=True)
    alt = "|".join(re.escape(re.sub(r"^TX-?", "", t)) for t in ids)
    # 초안 표 · 목록에는 "TX" 없이 숫자 ID 만 쓰는 경우가 많다 → 사례의 ID 와 같은 숫자는 거래 ID 로 본다
    return re.compile(rf"(?<![A-Za-z0-9_.,:])(?:TX-?)?(?:{alt})(?![0-9]|[.,]\d)|(?<![A-Za-z0-9_])TX-?\d+(?![0-9])")


def _auto_refs(text: str, facts: CaseFacts, pat: re.Pattern) -> list[str]:
    """refs 없는 초안 문장: 문장에 나온 거래(없으면 대상 거래)의 모든 열 + 집계 + 기준 계산값을 연결해 본다.
    → 다른 거래의 값을 쓰면 MISBOUND · TX_AMOUNT_MISMATCH, 없는 값이면 UNBOUND 로 잡힌다."""
    txs = facts.txs()
    ids = []
    for m in pat.finditer(text):
        d = re.sub(r"\D", "", m.group(0))
        tid = m.group(0) if m.group(0) in txs else next((k for k in txs if re.sub(r"\D", "", k) == d), None)
        if tid and tid not in ids:
            ids.append(tid)
    ids = ids or [facts.target.tx_id]
    refs = [f"tx:{t}.{f}" for t in ids for f in ("timestamp", "sender", "receiver", "amount_paid", "amount_received",
                                                  "amount_usd") if getattr(txs[t], f) is not None]
    refs += [f"agg:{k}" for k in facts.aggregates] + [f"crit:{c.id}.{k}" for c in facts.criteria for k in c.values]
    return refs


def _constants(facts: CaseFacts) -> dict[str, float]:
    out: dict[str, float] = {f"criterion_id:{c}": float(c) for c in CRITERIA}
    for cid, d in CRITERIA.items():
        for k, v in d["thresholds"].items():
            out[f"threshold:{cid}.{k}"] = float(v)
    if facts.score is not None:
        out["score"] = float(facts.score)
    if facts.rank_in_day is not None:
        out["rank_in_day"] = float(facts.rank_in_day)
    return out


def score_report_draft(draft: Any, facts: CaseFacts, laws: dict[str, LawChunk] | None = None,
                       registry: dict[str, KBDoc] | None = None) -> dict:
    registry = registry or DEFAULT_REGISTRY
    text, narrative, cits = _to_text(draft)
    text = text.replace(facts.case_id, " " * len(facts.case_id))
    pat = _tx_pattern(facts)
    consts = _constants(facts)
    accounts = _accounts(facts)
    txs = facts.txs()

    # 1) 필수 항목 · 순서
    lines = text.splitlines()
    heads = [(i, ln) for i, ln in enumerate(lines) if HEADING.match(ln)]
    pos = []
    for name, rx in REQUIRED_ITEMS:
        hit = next((i for i, ln in heads if rx.search(ln)), None)
        if hit is None:
            hit = next((i for i, ln in enumerate(lines) if rx.search(ln)), None)
        pos.append(hit)
    present = [p is not None for p in pos]
    found_pos = [p for p in pos if p is not None]
    in_order = found_pos == sorted(found_pos)
    disclaimer = bool(DISCLAIMER_RE.search(text))

    # 2) 문장별 검증
    res = Result()
    sentences: list[tuple[str, str, list[str] | None, int]] = []   # (where, text, refs, section)
    section = 0
    for i, ln in enumerate(lines):
        if HEADING.match(ln):
            section = next((k + 1 for k, (_n, rx) in enumerate(REQUIRED_ITEMS) if rx.search(ln)), section)
            continue
        if not ln.strip() or META_LINE.match(ln):
            if ln.strip().startswith("검증"):
                break          # to_markdown 의 검증 결과 꼬리는 초안 내용이 아님
            continue
        body = re.sub(r"^\s*[-*•]\s*", "", ln)
        for k, s in enumerate(SENT_SPLIT.split(body)):
            sentences.append((f"line[{i}].{k}", s, None, section))
    for j, n in enumerate(narrative):
        sentences.append((f"narrative[{j}]", str(n.get("text", "")), list(n.get("refs", [])), 5))

    n_amount = n_date = n_rel = 0
    amount_raw: dict[str, set[str]] = {}
    date_raw: dict[str, set[str]] = {}
    for where, s, refs, sec in sentences:
        # 본문 속 인용(조각 ID · 따옴표 원문)은 아래 인용 대조에서 보므로 사실 대조에서는 가린다
        s_chk = QUOTE_IN_TEXT.sub(lambda m: " " * len(m.group(0)), CHUNK_IN_TEXT.sub(lambda m: " " * len(m.group(0)), s))
        r = refs if refs is not None else _auto_refs(s_chk, facts, pat)
        kind = "criterion" if sec == 5 else "fact"
        check_statement(s_chk, r, facts, where, res, allowed_constants=consts, tx_pattern=pat, kind=kind)
        # 금액 · 날짜 · 관계 서술 수 세기(분모)
        masked = s
        for a, b, *_x in _account_spans(s, accounts):
            masked = masked[:a] + " " * (b - a) + masked[b:]
        masked = re.sub(pat, lambda m: " " * len(m.group(0)), masked)
        dts = [m.group(0) for m in DT_RE.finditer(masked)]
        masked2 = DT_RE.sub(lambda m: " " * len(m.group(0)), masked)
        dts += [m.group(0) for m in TIME_RE.finditer(masked2)]
        n_date += len(dts)
        date_raw[where] = set(dts)
        amts = {raw for x, d, p, raw, a, b in _number_spans(masked2)
                if not p and (CURRENCY_AFTER.match(masked2[b:b + 6]) or AMOUNT_WORD.search(s)
                              or any(isinstance(v, (int, float)) and abs(v - x) < 0.5 for t in txs.values()
                                     for v in (t.amount_paid, t.amount_received, t.amount_usd) if v is not None))}
        n_amount += len(amts)
        amount_raw[where] = amts
        n_rel += sum(1 for *_x, role in _account_spans(s, accounts) if role)
        # 표 형식 "송금 계좌: X" · "수취 계좌: Y" — 문장에 거래 ID 가 없으면 대상 거래 기준
        ids = [m.group(0) for m in pat.finditer(s)]
        subj = facts.target if not ids else txs.get(next((k for k in txs if re.sub(r"\D", "", k) == re.sub(r"\D", "", ids[0])), ""))
        for rx, want_attr in ((KV_FROM, "sender"), (KV_TO, "receiver")):
            for m in rx.finditer(s):
                n_rel += 1
                if subj is not None and m.group(2) != getattr(subj, want_attr):
                    res.add("RELATION_MISMATCH", where, f"{subj.tx_id} 의 {m.group(1)} 계좌는 {getattr(subj, want_attr)} 인데 "
                            f"{m.group(2)} 로 씀", expected=getattr(subj, want_attr), found=m.group(2))

    def wrong(codes: set[str], raws: dict[str, set[str]]) -> int:
        bad = set()
        for i in res.issues:
            if i.code in codes and i.where in raws:
                f = str(i.found) if i.found is not None else ""
                if i.code in ("TX_AMOUNT_MISMATCH", "DATETIME_MISMATCH", "FUTURE_REFERENCE") or f in raws[i.where]:
                    bad.add((i.where, f))
        return len(bad)

    amount_wrong = wrong({"TX_AMOUNT_MISMATCH", "MISBOUND_NUMBER", "UNBOUND_NUMBER"}, amount_raw)
    date_wrong = wrong({"DATETIME_MISMATCH", "FUTURE_REFERENCE"}, date_raw)
    rel_wrong = sum(1 for i in res.issues if i.code == "RELATION_MISMATCH")

    # 3) 인용
    cit_res = Result()
    text_cits = []
    for ln in lines:
        for m in CHUNK_IN_TEXT.finditer(ln):
            q = QUOTE_IN_TEXT.search(ln[m.end():])
            text_cits.append({"doc_id": m.group(0), "purpose": "본문 인용", **({"quote": q.group(1)} if q else {})})
    all_cits = list(cits) + text_cits
    check_citations(all_cits, cit_res, registry, laws)
    bad_cits = sorted({int(i.where.split("[")[1].rstrip("]")) for i in cit_res.issues if i.severity == "error"})
    law_mentions = [m.group(0) for ln in lines for m in LAW_MENTION.finditer(ln) if not CHUNK_IN_TEXT.search(ln)]

    # 4) 담당자가 고칠 항목
    must_fix: list[dict] = []
    for (name, _rx), ok in zip(REQUIRED_ITEMS, present):
        if not ok:
            must_fix.append({"where": "required_items", "codes": ["REQUIRED_ITEM_MISSING"], "text": name})
    if not in_order:
        must_fix.append({"where": "required_items", "codes": ["REQUIRED_ITEM_ORDER"], "text": "시행령 제7조 제1항 순서와 다름"})
    if not disclaimer:
        must_fix.append({"where": "disclaimer", "codes": ["DISCLAIMER_MISSING"], "text": "모의 양식 고지 없음"})
    text_of = {w: s for w, s, *_x in sentences}
    for where, codes in res.blocked().items():
        must_fix.append({"where": where, "codes": codes, "text": text_of.get(where, "")})
    for k in bad_cits:
        must_fix.append({"where": f"citations[{k}]", "codes": [i.code for i in cit_res.issues if i.where == f"citations[{k}]"],
                         "text": all_cits[k].get("doc_id", "")})
    for m in law_mentions:
        must_fix.append({"where": "law_mention", "codes": ["LAW_MENTION_UNVERIFIED"], "text": m})

    def rate(n: int, w: int) -> float | None:
        return None if n == 0 else round(1 - w / n, 4)

    blocked = res.blocked()
    return {
        "mock_form": True,
        "required_items": {"names": [n for n, _ in REQUIRED_ITEMS], "present": present, "n_present": sum(present),
                           "in_order": in_order},
        "disclaimer": disclaimer,
        "amounts": {"n": n_amount, "wrong": amount_wrong, "accuracy": rate(n_amount, amount_wrong)},
        "dates": {"n": n_date, "wrong": date_wrong, "accuracy": rate(n_date, date_wrong)},
        "relations": {"n": n_rel, "wrong": rel_wrong, "accuracy": rate(n_rel, rel_wrong)},
        "citations": {"n": len(all_cits), "ok": len(all_cits) - len(bad_cits),
                      "match_rate": None if not all_cits else round(1 - len(bad_cits) / len(all_cits), 4),
                      "unverified_law_mentions": len(law_mentions)},
        "n_sentences": len(sentences),
        "unverified_claims": len(blocked) + len(law_mentions) + len(bad_cits),
        "must_fix": must_fix,
        "n_must_fix": len(must_fix),
        "issues": [i.to_dict() for i in res.issues] + [i.to_dict() for i in cit_res.issues],
    }
