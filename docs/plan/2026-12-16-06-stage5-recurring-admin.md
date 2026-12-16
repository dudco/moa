# 5단계 세부 계획·결과: 정기 거래·관리자

- 로드맵: [2026-12-16-01-roadmap.md](2026-12-16-01-roadmap.md) 5단계
- 상태: **완료** (2026-12-16)
- 범위: FEAT-11(정기 거래), FEAT-12(관리자), FUNC-14(시스템 계정)·15·31·32·33

## 산출물

| 파일 | 내용 | 명세 |
|---|---|---|
| `src/services/recurring.py` | 규칙 등록(QRY-14·35)·목록·중지, 실행기 `run_recurring_rules`(QRY-36~39, QRY-16) | FUNC-31, 32 |
| `src/jobs/recurring.py` | cron 배치 진입점 `python -m src.jobs.recurring [--date]` (moa_batch) | FUNC-32 |
| `src/services/admin.py` | 시스템 계정 추가, `is_admin`, 정합성 점검(QRY-40~42, moa_audit) | FUNC-15, 33 |
| `src/api/admin.py` | `POST /api/admin/accounts`, `POST /api/admin/accounts/{aid}/deactivate`, `POST /api/admin/recurring/run?date=`, `GET /api/admin/integrity?ledger_id=` / `GET·POST /api/ledgers/{id}/recurring-rules`, `POST …/recurring-rules/{rid}/deactivate` | |
| `src/db.py` | 풀 생성에 잠금 추가(여러 스레드가 처음 동시에 connect()할 때 풀이 두 개 생기던 문제) | |
| `tests/test_recurring_admin.py` | pytest 6개 (전체 59개) | TEST-17 일부, 22, 28, SC-06, SC-12 |

## 결정 사항

- **관리자 확인 위치**: 시스템 계정 추가·비활성화는 앱이 확인하지 않고 RLS(`is_admin()`)에 맡긴다 → 일반 사용자는 403 `FORBIDDEN` + `detail.db`(TEST-17). [지금 실행]과 정합성 점검은 RLS를 우회하는 `moa_batch`·`moa_audit` 연결을 쓰므로 앱이 먼저 DB의 `is_admin()`을 확인한다 → 403 "관리자만 사용할 수 있습니다". 세션 쿠키의 역할이 아니라 DB의 현재 값을 본다.
- **실행기 결과**: `{run_date, created, skipped, failed, entries[{rule, description, entry_id, date}], failures[{rule, error, message}]}`. `skipped`는 헤더가 이미 있어(`uq_entry_recurring`) 건너뛴 회차, 다른 실행기가 잠근 규칙(SKIP LOCKED)은 세지 않는다.
- 밀린 달은 한 규칙에서 최대 120회차까지 반복한다(무한 반복 방지).
- 잔액 부족 등으로 실패한 회차는 그 회차만 롤백되고 `next_run_date`가 그대로라 다음 실행 때 다시 시도한다. CLI는 실패가 있으면 종료 코드 1.
- 정기 전표 작성자(`created_by`)는 규칙을 만든 사람이다. 엄격 예산 검사는 트리거가 `recurring_id`로 건너뛴다.
- 규칙 등록 때 앱이 확인하는 것: 지갑이 이 가계부의 사용 중인 지갑인지, 분류 계정이 수입이면 수익·지출이면 비용인지(아니면 422). 다른 가계부 계정은 RLS로 안 보여 422 `INVALID_ACCOUNT`. `recurring_rule`에는 계정-가계부 일치 FK가 없어서 이 확인이 필요하다.
- 시작월·종료월은 그 달 1일로 맞춘다. 종료월 < 시작월은 `ck_rr_period`가 422.
- 규칙 목록·중지 API(`GET …/recurring-rules`, `POST …/{rid}/deactivate`)는 설정 화면용으로 추가했다(명세에는 등록만 있음).

## 실행 방법

```bash
uv run python -m src.jobs.recurring                     # 오늘 기준
uv run python -m src.jobs.recurring --date 2026-11-25   # 기준일 지정
docker compose exec app uv run --no-sync python -m src.jobs.recurring --date 2026-11-25
# cron 예: 10 0 * * * cd /srv/moa && uv run python -m src.jobs.recurring >> logs/recurring.log 2>&1
```

## 검증 결과 (2026-12-16, 로컬 PostgreSQL 16 + moa_test)

`uv run pytest` → **59 passed** (약 25초, 2회 연속 통과)

- TEST-22 (SC-06): 실행기 2개 동시(threading.Barrier) → 시드 규칙 1·2·4의 전표 합계 정확히 3개(11-15 통신비, 11-25 월급 2건), 통장 +7,000,000, 카드 +89,000, 다음 실행일 12월. 관리자 API로 재실행 created 0, 지민 403
- 규칙 등록: 31일 규칙 2027-02 → 02-28, EDITOR 403, 지출에 수익 계정 422, 안 보이는 지갑 422 `INVALID_ACCOUNT`, 다른 가계부 지갑 422, 종료월 < 시작월 422
- 실행기: 9월 시작 월급 → 9·10·11월 3회 따라잡기, 종료월 10월인 규칙은 9·10월(31일 → 30·31일) 뒤 비활성화, 현금 부족 규칙은 실패로 보고되고 날짜 유지 → 잔액을 채운 뒤 재실행에서 생성, 엄격 예산 1,000원이어도 정기 지출 기록
- SC-12: 시스템 계정 추가 ADMIN 201 / 지민 403(RLS), 모든 가계부 트리에 표시, 비활성화도 ADMIN만
- TEST-28: 정합성 점검 처음 0건·시산표 차이 0 → moa_owner로 현금 잔액 +5,000 변조 → 그 지갑만 `stored 15,000 / ledger_sum 10,000 / diff 5,000`, 시산표는 0. 지민 403
- 개발 DB에서 `python -m src.jobs.recurring --date 2026-11-25` → "생성 3"(휴대폰 2회선, 지민 월급, 서준 월급), 다시 실행 → "생성 0"

## 시나리오와 다른 점 (7단계 문서 맞춤 목록에 추가)

- 배치 실행 명령은 `python -m moa.jobs.recurring`이 아니라 `python -m src.jobs.recurring`(ADR 2026-12-16-02).
- 실행기 응답에 `failures` 목록을 더했다.

## 다음 단계로 넘길 것

- 6단계: 화면(FastAPI + Jinja2 + fetch, ADR 2026-12-16-01). 지금까지 만든 JSON API를 화면에서 호출한다.
