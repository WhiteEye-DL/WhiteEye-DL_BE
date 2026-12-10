"""인용 가능한 지식베이스 문서 목록(초안). 실제 목록은 RAG 지식베이스(이재혁 담당)의 색인으로 바꾼다.

- jurisdiction: KR(국내 법령 · 고시) / US / INTL(국제기구). 국내 법령만 '법적 근거'로 인용할 수 있다.
- verbatim: 원문 인용 허용 여부. 국내 법령 · 고시는 저작권법 제7조 비보호 저작물.
  FATF 자료는 사전 서면 허가 없는 복제 · 번역 금지 고지가 있어 요약 + 링크만 쓴다.
  FFIEC 는 이용 조건 확인 전이라 요약 + 링크만 쓴다.
- articles: 인용 가능한 조항(원문 대조 완료분). None 이면 조항 단위가 아닌 문서.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class KBDoc:
    doc_id: str
    title: str
    jurisdiction: str
    verbatim: bool
    articles: frozenset[str] | None = None
    url: str | None = None


def _a(*xs: str) -> frozenset[str]:
    return frozenset(xs)


DEFAULT_REGISTRY: dict[str, KBDoc] = {d.doc_id: d for d in [
    KBDoc("특금법", "특정 금융거래정보의 보고 및 이용 등에 관한 법률", "KR", True,
          _a("제4조제1항", "제4조제3항", "제4조제6항", "제5조의4", "제12조")),
    KBDoc("특금법시행령", "특정 금융거래정보의 보고 및 이용 등에 관한 법률 시행령", "KR", True, _a("제7조제1항")),
    KBDoc("보고감독규정", "특정 금융거래정보 보고 및 감독규정", "KR", True, _a("제3조", "제4조", "제6조", "제7조")),
    KBDoc("업무규정", "자금세탁방지 및 공중협박자금조달금지에 관한 업무규정", "KR", True,
          _a("제76조", "제77조", "제78조", "제79조", "제80조", "제82조제2항", "제85조")),
    KBDoc("FFIEC_APPX_F", "FFIEC BSA/AML Examination Manual, Appendix F", "US", False,
          url="https://bsaaml.ffiec.gov/manual/Appendices/07"),
    KBDoc("FATF_EGMONT_TBML_2021", "FATF·Egmont Group, Trade-based Money Laundering Risk Indicators (2021)", "INTL", False,
          url="https://www.fatf-gafi.org/en/publications/Methodsandtrends/Trade-based-money-laundering-indicators.html"),
    KBDoc("FATF_PML_2018", "FATF, Professional Money Laundering (2018)", "INTL", False,
          url="https://www.fatf-gafi.org/en/publications/Methodsandtrends/Professional-money-laundering.html"),
]}


def norm_article(s: str) -> str:
    return "".join(s.split())
