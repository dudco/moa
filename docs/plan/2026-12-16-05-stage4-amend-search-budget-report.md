# 4단계 세부 계획·결과: 정정·검색·예산·보고서

- 로드맵: [2026-12-16-01-roadmap.md](2026-12-16-01-roadmap.md) 4단계
- 상태: **완료** (2026-12-16)
- 범위: FEAT-06(취소·정정), FEAT-07(검색·상세), FEAT-08·09(예산), FEAT-10(보고서), FUNC-20~30·34·35

## 산출물

| 파일 | 내용 | 명세 |
|---|---|---|
| `src/services/journal.py` | `reverse_entry`(QRY-21~23), `cancel_entry`, `amend_entry`, `get_entry`(QRY-24), `search_entries`(QRY-25·26) | FUNC-20~23 |
| `src/services/budget.py` | `set_budget`(QRY-27 upsert), `copy_budgets`(QRY-28), `get_budget_status`(QRY-29) | FUNC-24~26 |
| `src/services/report.py` | QRY-30~34와 `get_report`(REPEATABLE READ READ ONLY + statement_timeout 5s) | FUNC-27~30, 34, 35 |
| `src/api/entries.py` | `GET …/entries`(검색), `GET …/entries/{eid}`, `POST …/{eid}/cancel`, `POST …/{eid}/amend` | |
| `src/api/budgets.py` | `GET·PUT …/budgets/{month}`, `POST …/budgets/{month}/copy-from/{src}`, `GET …/report?month=` | |
| `tests/test_amend.py`, `tests/test_budget_report.py` | pytest 9개 추가 (전체 53개) | TEST-12, 13, 20·21 일부, SC-04·05·10 |

## 결정 사항

### 취소·정정

- 원 전표는 고치지 않는다. 취소 = 역분개 1개, 정정 = 역분개 + 새 전표(`amends_entry_id`)를 한 트랜잭션에서.
- 대상 확인(QRY-21)은 잠그지 않는다. 동시에 고치면 `uq_entry_reverses`가 판정해 나중 사람이 409 `ALREADY_AMENDED`. 앞 사람이 이미 커밋한 뒤에 도착하면 QRY-21이 0행이라 409 `NOT_EDITABLE`이다(둘 다 409, 화면은 최신 내용을 다시 불러오면 된다).
- 0행 구분: 이 가계부에 그 전표가 없으면 404, 있는데 이미 취소·정정됐거나 기초 잔액·역분개 전표면 409 `NOT_EDITABLE` "이미 취소되었거나 정정할 수 없는 전표입니다 (#id)".
- `Idempotency-Key`: 취소는 역분개 전표에, 정정은 새 전표에 `request_id`로 단다(QRY-22의 `$2`). 재전송은 200 + `Idempotent-Replayed`로 `{reversal_entry_id, new_entry_id?, replayed: true}`. 앞 요청이 이미 커밋된 뒤의 재전송은 QRY-21이 먼저 0행이 되므로, 그때도 키로 찾아 같은 응답을 준다.
- 정정 응답: `{reversal_entry_id, new_entry_id, lines, balances, warnings}`. `balances`에는 원 전표와 새 전표의 지갑이 모두 들어간다.
- 장애 주입 `X-Moa-Fault: after_reverse`(역분개 직후 예외)를 추가했다.
- 상세(QRY-24)에 `amended_by`(이 전표를 고친 새 전표 번호)와 `account_id`를 더했다. 화면의 "수정됨 → #2704" 표시용.

### 검색

- 값이 있는 조건만 SQL에 붙이고(파라미터 `$n`), 정렬은 4종 화이트리스트(`date_desc`·`date_asc`·`amount_desc`·`amount_asc`). 금액 정렬이 같으면 날짜 → 번호 순.
- `from`·`to`가 없으면 이번 달. `from > to`면 422. 키워드의 `%`·`_`·`\`는 이스케이프(`ESCAPE '\'`).
- 목록과 건수·합계를 REPEATABLE READ READ ONLY 한 트랜잭션에서 실행한다. 취소된 전표와 역분개는 숨긴다.
- 응답: `{items, total_count, total_amount, page, pages}`. 항목 키는 시나리오와 같게 `kind`, `created_by`(이름).

### 예산

- `PUT …/budgets/{month}` 본문 `{account_id(없으면 월 전체), amount, alert_ratio(0.01 단위, 기본 0.8), is_strict}`. 새로 만들면 201, 고치면 200(`xmax = 0`).
- `{month}`는 그 달 아무 날짜나 받아 1일로 맞춘다.
- 현황 응답 키: `budget_id, account_id, account, budget, spent, remaining, used_pct, is_strict, status`.

### 보고서

- `GET …/report?month=2026-10-01` → `{month, pnl_trend, expense_breakdown, members, tags, balance_sheet: {as_of, rows}}`.
- 손익 추이는 보고서 달을 포함한 최근 6개월. **태그별 지출(FUNC-30)의 기간도 같은 6개월**로 정했다(명세에 기간이 없음, 시나리오 예시 금액이 한 달보다 커서).
- 재무상태 기준일은 그 달 말일. 저장된 `balance`가 아니라 원장으로 계산한다.
- 5초를 넘으면 503 `TIMEOUT`(Retry-After 1). 테스트는 제한을 100ms로 낮춰 확인한다.

## 검증 결과 (2026-12-16, 로컬 PostgreSQL 16 + moa_test)

`uv run pytest` → **53 passed** (약 25초, 2회 연속 통과)

- TEST-12: 같은 전표 동시 정정(앞 요청 before_commit:1.0) → 201 1건 + 409 1건, 역분개 1개, 카드 잔액은 이긴 쪽 기준
- TEST-13: 수입 취소 201(통장 원래대로), 두 번째 취소 409 `NOT_EDITABLE`, 역분개·기초 잔액 전표 취소 409, 쓰고 난 수입 취소 409 `INSUFFICIENT_BALANCE`
- 정정 후 검색에는 새 전표만, 원 전표 상세에 `reversed_by`·`amended_by`. 잘못된 정정(잔액 부족)은 역분개까지 롤백
- 검색: 기간·유형·대분류(하위 포함)·지갑·금액 범위·키워드(가맹점+메모)·`%`/`_` 그대로·태그·정렬 4종·페이지·합계, 잘못된 sort/size 422
- SC-04·TEST-21: 예산 upsert 201/200, 월 전체 하나, 소분류 422 "예산은 비용 대분류에만…", 수익 계정 422, EDITOR 403, **복사 동시 2회 → 3 / 0**, 다시 복사 0
- SC-05: 보고서 다섯 표의 값(손익·저축률·비중·전월 대비·구성원 0건 포함·태그·재무상태 순자산 = 자산 − 부채), 시간 초과 503
- 시드 가계부 1로 직접 확인: 스타벅스 검색, 식비 대분류 검색, 10월 보고서 응답 약 30ms

## 시나리오와 다른 점 (7단계 문서 맞춤 목록에 추가)

- SC-10 (a)의 지는 쪽 오류는 도착 시점에 따라 `ALREADY_AMENDED` 또는 `NOT_EDITABLE`(둘 다 409).
- 시드 금액이 달라 SC-03·05의 검색 건수·보고서 금액 예시가 실제와 다르다.

## 다음 단계로 넘길 것

- 5단계: 정기 거래(FUNC-31·32, moa_batch, `python -m src.jobs.recurring`), 관리자(FUNC-15·33, moa_audit).
