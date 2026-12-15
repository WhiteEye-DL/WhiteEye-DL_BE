# 검증기 사본 (읽기 전용)

AI 저장소 검증기를 BE가 그대로 쓰려고 복사한 것이다. **여기서 고치지 않는다** — 고칠 것은 AI 저장소에 PR로 내고, 아래 스크립트로 다시 받는다.

- 출처: [WhiteEye-DL_AI](https://github.com/WhiteEye-DL/WhiteEye-DL_AI) `src/whiteeye/review/` (`main` — AI #6 검증기 + #8 근거 검사 + #10 남은 규칙)
- 커밋: `298610715a93d7dc47e58356a3c49c00aee7b4a1`
- 다시 받기: `bash scripts/sync_review_validator.sh <커밋 또는 브랜치>` (AI 저장소 `main`이 바뀌면 다시 받는다)
- 표준 라이브러리만 쓴다(추가 의존성 없음)

| 파일 | SHA-256 |
|---|---|
| `__init__.py` | `d9c4fd17b067c7dcaf60bc967ff78f97985564f4bb639a28edca845378f38133` |
| `kb_laws.py` | `06ca5792d371123a32bf7c42024f96ff2c235a6f50b335c81780b9b147bf6f66` |
| `kb_registry.py` | `d531c75c084633115bdefbfcee1d3ada85a79480a421ae6cba979dfcfd2960b5` |
| `report.py` | `22368e45e52dcd8b557c0b6dd9bd0b966b973ecb936e05b866923832ebdaefee` |
| `report_eval.py` | `a11588a84eb25ba6d68f286d9a506dcfaa579d6f51ab5d07a1f8ae38915b8918` |
| `schema.py` | `02b4cbc298a2b531ebf932d14d827ad10466f2030c66e6951660f88120d095d5` |
| `validate.py` | `27bfc60daa22e1917b8ac4fb1de0285f44d5af838be48a0350717dad1d04f3d5` |

## 알려진 한계 (main b8f64cf)

2dfc77b의 한계 1~4(부정어 앞에서 끊은 인용 · `citation_idx` 범위 · ⑤와 ④ 3건 기준 · ④ 비율 값)는 AI #10에서 고쳐졌다.

1. 은행 시야 문장에 「070」이나 「③」을 쓰면 근거 없는 숫자로 막는다(`tests/test_view_bank_scope.py` C4, 예정된 실패). BE 템플릿은 숫자 없이 쓴다.
2. 독립 평가(틀린 문장 50개 중 38개 차단, 올바른 문장 20개 중 3개 오차단)는 2dfc77b 때 작은 평가셋으로 잰 초기 결과다. 최종 검증된 성능으로 쓰지 않는다.
