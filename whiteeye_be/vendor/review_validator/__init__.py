"""심사 · 보고 지원: CaseFacts 구조, AI 출력 검증기, 모의 보고서 템플릿 (팀 합의 전 초안).

RAG 검색 · 생성 파이프라인은 이 패키지에 없다(이재혁 담당 모듈). 여기서는 그 출력을 받아 확인만 한다.
"""
from .kb_laws import LawChunk, kb_version, load_laws
from .kb_registry import DEFAULT_REGISTRY, KBDoc
from .report import build_report, to_markdown
from .schema import CRITERIA, CaseFacts, CriterionResult, RelatedTx, TxFact
from .validate import Issue, Result, annotate_opinion, validate_opinion
from .report_eval import score_report_draft

__all__ = ["CRITERIA", "CaseFacts", "CriterionResult", "RelatedTx", "TxFact", "DEFAULT_REGISTRY", "KBDoc", "LawChunk", "load_laws", "kb_version",
           "Issue", "Result", "validate_opinion", "annotate_opinion", "build_report", "to_markdown", "score_report_draft"]
