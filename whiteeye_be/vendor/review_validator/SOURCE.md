# 검증기 사본 (읽기 전용)

AI 저장소 검증기를 BE가 그대로 쓰려고 복사한 것이다. **여기서 고치지 않는다** — 고칠 것은 AI 저장소에 PR로 내고, 아래 스크립트로 다시 받는다.

- 출처: [WhiteEye-DL_AI](https://github.com/WhiteEye-DL/WhiteEye-DL_AI) `src/whiteeye/review/` (PR #6 `feat/review-validator`, 합쳐지기 전)
- 커밋: `def7e494cd6ea387d6b36f63a6463127a980dad1`
- 다시 받기: `bash scripts/sync_review_validator.sh <커밋 또는 브랜치>` (AI #6이 `main`에 합쳐지면 `main`으로 다시 받는다)
- 표준 라이브러리만 쓴다(추가 의존성 없음)

| 파일 | SHA-256 |
|---|---|
| `__init__.py` | `d9c4fd17b067c7dcaf60bc967ff78f97985564f4bb639a28edca845378f38133` |
| `kb_laws.py` | `72aaedb8698985a4047b9837bd247685ffc8b9b51eebe0f612f9632079a7511c` |
| `kb_registry.py` | `d531c75c084633115bdefbfcee1d3ada85a79480a421ae6cba979dfcfd2960b5` |
| `report.py` | `22368e45e52dcd8b557c0b6dd9bd0b966b973ecb936e05b866923832ebdaefee` |
| `report_eval.py` | `a11588a84eb25ba6d68f286d9a506dcfaa579d6f51ab5d07a1f8ae38915b8918` |
| `schema.py` | `10180c93dcf9d8c357576f420fef331333248665af6f42c10c0723d4b4bf4a75` |
| `validate.py` | `b28c6e911d0336a0609010820317aa3b7e3e3c5b758ffd722b4b1bdb974b6d75` |
