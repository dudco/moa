# ADR 2026-12-16-03. 트리거 오류 코드 규칙과 격리 수준 가드의 SQLSTATE

- 상태: **채택** (2026-12-16)
- 관련: 시나리오 4.1 오류 변환표, BR-09, TEST-08, FUNC-37

## 배경

FUNC-37(`translate_error`)은 DB 오류를 **SQLSTATE + 제약 이름**으로 HTTP 상태에 대응시킨다. 시나리오 4.1 변환표는 `ck_account_balance`, `strict_budget`, `entry_balanced`, `entry_shape`, `reversal_mirror`처럼 트리거가 던지는 오류에도 제약 이름이 있다고 가정한다. 격리 수준 가드(지출 기록이 READ COMMITTED가 아닐 때)의 SQLSTATE는 정해져 있지 않았다.

## 결정

1. 트리거가 던지는 규칙 위반은 모두 `RAISE … USING ERRCODE = 'check_violation'(23514), CONSTRAINT = '<이름>'`으로 던진다. psycopg에서는 `e.sqlstate`와 `e.diag.constraint_name`으로 읽는다. 메시지 문구는 사용자에게 그대로 보여 줄 수 있는 한국어로 쓴다.

   | 제약 이름 | 던지는 곳 | HTTP |
   |---|---|---|
   | `ck_account_balance` | `fn_line_post` 조건부 UPDATE 0행 | 409 INSUFFICIENT_BALANCE |
   | `strict_budget` | `fn_line_post` 예산 합계 | 409 BUDGET_EXCEEDED |
   | `entry_balanced` | `fn_entry_check` (라인 < 2, 차변 ≠ 대변) | 422 UNBALANCED_ENTRY |
   | `entry_shape`, `reversal_mirror` | `fn_entry_check` | 422 INVALID_ENTRY |
   | `account_depth`, `account_scope`, `account_immutable`, `budget_top_level`, `budget_scope`, `line_account_scope`, `line_account_active`, `line_equity` | 각 가드 트리거 | 422 VALIDATION_ERROR |

2. **격리 수준 가드는 `55000`(object_not_in_prerequisite_state) + `CONSTRAINT = 'isolation_guard'`**로 던진다. 사용자 입력 문제가 아니라 앱 설정 오류이므로 23514와 구분하고, FUNC-37은 이를 500 `ISOLATION_GUARD`로 바꾼다.
   - 사용자 정의 코드(예: `MOA01`)는 표준 클래스가 아니어서 드라이버·로그 도구가 분류하지 못하고, `P0001`(raise_exception)은 다른 PL/pgSQL 오류와 섞인다.
3. append-only 위반은 `23001`(restrict_violation) + `ledger_append_only`. 앱 계정은 GRANT가 없어 먼저 `42501`로 막히므로, 이 오류는 소유자 계정으로 직접 수정을 시도할 때만 나온다.

## 확인

`SET TRANSACTION ISOLATION LEVEL REPEATABLE READ`로 지출을 기록하면
`55000 isolation_guard: 지출 기록은 READ COMMITTED 격리 수준에서만 할 수 있습니다 (현재 repeatable read)`가 난다 (2026-12-16, 로컬 PostgreSQL 16.15).
