# 검증기 사본 (읽기 전용)

AI 저장소 검증기를 BE가 그대로 쓰려고 복사한 것이다. **여기서 고치지 않는다** — 고칠 것은 AI 저장소에 PR로 내고, 아래 스크립트로 다시 받는다.

- 출처: [WhiteEye-DL_AI](https://github.com/WhiteEye-DL/WhiteEye-DL_AI) `src/whiteeye/review/` (`main` — AI #6 검증기 + #8 근거 검사 + #10 남은 규칙 + #13 은행 시야 `view_bank` + #14 은행 번호 정확 비교)
- 커밋: `a7a997090cc3e53f9fe31b129c698aa5ceb1b9ed`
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
| `validate.py` | `76c88bdea6f3c6fc9ade2d2cb1e08bf0f888aaae3636eaf8158828451c26b1ec` |

## 알려진 한계 (main a7a9970)

2dfc77b의 한계 1~4(부정어 앞에서 끊은 인용 · `citation_idx` 범위 · ⑤와 ④ 3건 기준 · ④ 비율 값)는 AI #10에서 고쳐졌다.

b8f64cf의 한계 1(은행 시야 문장의 「070」을 근거 없는 숫자로 막음, C4)은 AI #13 · #14에서 고쳐졌다. 은행 번호는 원본 문자열끼리 정확히 같아야 같은 은행이고(012 · 0012 구분), 사례 값이 정수로 바꾼 계좌 키 앞자리('70')일 때만 글 쪽 앞자리 0을 무시한다.

1. 다섯 자리가 넘는 은행 번호(예 0033355)는 은행 번호로 알아보지 못해 근거 없는 숫자(`UNBOUND_NUMBER`)로 막는다. 막히는 쪽이라 070 시연에는 지장 없다.
2. 독립 평가(틀린 문장 50개 중 38개 차단, 올바른 문장 20개 중 3개 오차단)는 2dfc77b 때 작은 평가셋으로 잰 초기 결과다. 최종 검증된 성능으로 쓰지 않는다.
