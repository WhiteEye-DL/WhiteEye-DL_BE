# 검증기 사본 (읽기 전용)

AI 저장소 검증기를 BE가 그대로 쓰려고 복사한 것이다. **여기서 고치지 않는다** — 고칠 것은 AI 저장소에 PR로 내고, 아래 스크립트로 다시 받는다.

- 출처: [WhiteEye-DL_AI](https://github.com/WhiteEye-DL/WhiteEye-DL_AI) `src/whiteeye/review/` (`main` — AI #6 검증기 + #8 근거 검사)
- 커밋: `2dfc77b88b7678555f588483e74f81c37799aa93`
- 다시 받기: `bash scripts/sync_review_validator.sh <커밋 또는 브랜치>` (AI 저장소 `main`이 바뀌면 다시 받는다)
- 표준 라이브러리만 쓴다(추가 의존성 없음)

| 파일 | SHA-256 |
|---|---|
| `__init__.py` | `d9c4fd17b067c7dcaf60bc967ff78f97985564f4bb639a28edca845378f38133` |
| `kb_laws.py` | `72aaedb8698985a4047b9837bd247685ffc8b9b51eebe0f612f9632079a7511c` |
| `kb_registry.py` | `d531c75c084633115bdefbfcee1d3ada85a79480a421ae6cba979dfcfd2960b5` |
| `report.py` | `22368e45e52dcd8b557c0b6dd9bd0b966b973ecb936e05b866923832ebdaefee` |
| `report_eval.py` | `a11588a84eb25ba6d68f286d9a506dcfaa579d6f51ab5d07a1f8ae38915b8918` |
| `schema.py` | `10180c93dcf9d8c357576f420fef331333248665af6f42c10c0723d4b4bf4a75` |
| `validate.py` | `0b72f4d03079e10cde1485823c26d37e2005588ad16c915eb4109b44acaee098` |

## 알려진 한계 (main 2dfc77b, 2026-12-10 양대천 · 이재혁 확인)

AI 저장소가 연구개발 보류 중이라 아래는 재개 때 AI 쪽에서 고친다. 고쳐지면 다시 받고 이 절을 지운다.

1. **부정어 앞에서 끊은 인용이 통과한다** (`kb_laws.py` `_NEG_AFTER`). 예: `FTRA_Act-제4조-2`를 "…다른 사람에게 누설"까지만 인용하면 통과하고 절단 표시도 없다. 뜻이 반대로 읽힐 수 있다.
2. **`citation_idx` 범위 검사가 없다.** 없는 인용 번호를 가리켜도 막지 않는다.
3. **심사 기준 ⑤ · ④ 3건 기준값이 반영 안 됐다** (`schema.py` `CRITERIA[5]`가 「제안(합의 전)」, ④ 이전 송금 3건 기준 없음). BE는 #26(API v3.0)에서 반영했다.
4. **④ 비율 값을 기준선 근거로 못 알아본다.** '급증'이 든 문장은 `crit:4.multiple`이나 평균류 `agg:`만 근거로 받아서 BE 값 `crit:4.paid_to_median_ratio`가 걸린다(WEAK_SUPPORT). BE 템플릿은 그동안 ④ 문장에 '급증'을 쓰지 않는다(`review_assist.py`).
5. 독립 평가(틀린 문장 50개 중 38개 차단, 올바른 문장 20개 중 3개 오차단)는 작은 평가셋의 초기 결과다. 최종 검증된 성능으로 쓰지 않는다.
