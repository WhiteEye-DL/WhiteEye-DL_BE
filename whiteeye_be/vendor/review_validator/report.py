"""모의 의심거래 보고서 초안 (팀 합의 전 초안).

- 항목은 특금법 시행령 제7조 제1항이 정한 보고 기재 사항(1. 기관 명칭 · 소재지, 2. 일자 · 장소, 3. 상대방,
  4. 내용, 5. 의심되는 합당한 근거, 6. 분석에 필요한 사항)에 맞춘다.
- 공식 서식(보고감독규정 별지 제1호)이 아닌 **모의 양식**이며 실제 금융정보분석원 제출에 쓰지 않는다.
- 사실 항목(1~4, 6)은 CaseFacts 에서 프로그램이 채운다. 서술(5 의 근거 문장 · 추가 확인 사항)만 사람 또는 LLM 이 쓰고,
  그 서술은 validate.check_statement 로 검증한다.
- 초안 채점(고정 템플릿 · LLM 초안 · RAG 초안 비교 지표)은 report_eval.score_report_draft (docs/report_draft_study.md).
- 업무규정 제82조 제2항: 보고 여부 검토자 · 보고책임자는 보고서 작성자가 될 수 없다(소규모 예외) → 작성자와 검토자가
  같으면 오류로 표시한다.
"""
from __future__ import annotations

import re

from .schema import CRITERIA, CaseFacts
from .validate import TX_PATTERN_DEFAULT, Result, check_statement

DISCLAIMER = "모의 양식 — 공식 서식이 아니며 실제 금융정보분석원 보고에 사용하지 않음. AI 초안은 담당자 검토 전 참고 자료임."


def build_report(facts: CaseFacts, narrative: list[dict] | None = None, extra_checks: list[str] | None = None,
                 author: str = "", reviewer: str = "", institution: str = "(모의) WhiteEye 시연 기관",
                 tx_pattern: str | None = TX_PATTERN_DEFAULT) -> tuple[dict, Result]:
    """narrative: [{"text": ..., "refs": [...]}] — 의심 근거 서술. 반환: (보고서 dict, 검증 결과)."""
    t = facts.target
    met = [c for c in facts.criteria if c.met]
    res = Result()
    pat = re.compile(tx_pattern) if tx_pattern else None
    for i, s in enumerate(narrative or []):
        check_statement(str(s.get("text", "")), list(s.get("refs", [])), facts, f"narrative[{i}]", res, tx_pattern=pat)
    for i, s in enumerate(extra_checks or []):
        check_statement(str(s), [], facts, f"extra_checks[{i}]", res, tx_pattern=pat, kind="check")
    if author and reviewer and author == reviewer:
        res.add("ROLE_CONFLICT", "author/reviewer", "작성자와 검토자가 같음(업무규정 제82조 제2항, 소규모 예외 확인 필요)")
    if not author or not reviewer:
        res.add("ROLE_MISSING", "author/reviewer", "작성자 · 검토자를 모두 적어야 함", severity="warning")
    report = {
        "disclaimer": DISCLAIMER,
        "case_id": facts.case_id,
        "1_기관": {"명칭": institution, "소재지": "(모의)"},
        "2_일자_장소": {"거래 일시": t.timestamp, "송금 계좌": t.sender, "수취 계좌": t.receiver},
        "3_상대방": {"송금 계좌": t.sender, "수취 계좌": t.receiver,
                    "비고": "합성 데이터라 성명 · 실명번호 등 고객 정보 없음"},
        "4_거래_내용": {"거래 ID": t.tx_id, "지급 금액": t.amount_paid, "지급 통화": t.payment_currency,
                     "수취 금액": t.amount_received, "수취 통화": t.receiving_currency, "지급 방식": t.payment_format},
        "5_의심_근거": {
            "해당 심사 기준": [{"번호": c.id, "이름": CRITERIA[c.id]["name"], "계산값": c.values,
                           "근거 거래": list(c.evidence_tx_ids)} for c in met],
            "모델 위험도": {"점수": facts.score, "당일 순위": facts.rank_in_day},
            "서술": [s.get("text", "") for s in (narrative or [])],
            "비고": "심사 기준 수치는 팀 정의이며 법령 기준이 아님",
        },
        "6_분석_참고": {"관련 거래": [{"거래 ID": r.tx.tx_id, "관계": r.relation, "일시": r.tx.timestamp,
                                   "금액": r.tx.amount_paid, "통화": r.tx.payment_currency}
                                  for r in facts.related],
                     "추가 확인 사항": list(extra_checks or [])},
        "작성자": author, "검토자": reviewer,
        "검증": {"통과": res.ok, "문제": [f"{i.code} @ {i.where}: {i.message}" for i in res.issues]},
    }
    return report, res


def to_markdown(rep: dict) -> str:
    L = [f"# 의심거래 보고서 초안 (모의) — {rep['case_id']}", "", f"> {rep['disclaimer']}", ""]
    for key in ("1_기관", "2_일자_장소", "3_상대방", "4_거래_내용"):
        L.append(f"## {key.replace('_', ' ', 1).replace('_', '·')}")
        L += [f"- {k}: {v}" for k, v in rep[key].items()] + [""]
    g = rep["5_의심_근거"]
    L.append("## 5 의심되는 합당한 근거")
    for c in g["해당 심사 기준"]:
        L.append(f"- 기준 {c['번호']} {c['이름']}: {c['계산값']} (근거 거래 {', '.join(c['근거 거래']) or '-'})")
    L.append(f"- 모델 위험도: 점수 {g['모델 위험도']['점수']}, 당일 순위 {g['모델 위험도']['당일 순위']}")
    L += [f"- {s}" for s in g["서술"]] + [f"- ({g['비고']})", ""]
    L.append("## 6 분석에 필요한 사항")
    L += [f"- {r['거래 ID']} ({r['관계']}) {r['일시']} {r['금액']} {r['통화']}" for r in rep["6_분석_참고"]["관련 거래"]]
    L += [f"- 추가 확인: {s}" for s in rep["6_분석_참고"]["추가 확인 사항"]] + [""]
    L.append(f"작성자: {rep['작성자'] or '-'} / 검토자: {rep['검토자'] or '-'}")
    v = rep["검증"]
    L += ["", f"검증: {'통과' if v['통과'] else '실패'}"] + [f"- {p}" for p in v["문제"]]
    return "\n".join(L) + "\n"
