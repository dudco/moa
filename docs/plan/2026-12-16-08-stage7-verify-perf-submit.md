# 7단계 세부 계획·결과: 검증·성능·제출

- 로드맵: [2026-12-16-01-roadmap.md](2026-12-16-01-roadmap.md) 7단계
- 상태: **완료** (2026-12-16)
- 범위: 실서버 동시성 재현(TEST-06·07·12·14·21~23), 성능 비교(TEST-24~26), 명세서 Test 시트 결과, 설계 문서 맞춤, 시연 시나리오

## 산출물

| 파일 | 내용 |
|---|---|
| `tests/run_concurrent.py` | 실서버 대상 동시 요청 7종(cash, strict, amend, double-submit, copy, recurring, cross-transfer, all). 매번 새 가계부. 기대와 다르면 종료 코드 1 |
| `tests/demo_run.py` | 시연 리허설: 시드 직후 DB에서 SC-01 → SC-12를 HTTP로 실행하고 실제 값을 마크다운으로 출력 |
| `tests/explain_compare.py` | 앱이 보내는 SQL을 그대로 EXPLAIN (ANALYZE, BUFFERS). IDX-01 있음·없음(트랜잭션 안 DROP INDEX → ROLLBACK), RLS 없음(moa_audit)·있음(moa_app) |
| `migrations/perf/seed_perf.sql` | 사용자·가계부 1,248개 + 전표 21.2만(트리거를 그대로 거침, 약 3분) |
| `migrations/0004_tuning.sql` | `random_page_cost = 1.1` (DB 설정) |
| `src/api/deps.py` | `get_conn`을 async 의존성으로: 연결 차례를 이벤트 루프의 세마포어(풀 크기)에서 기다림 |
| `src/db.py` | 풀 크기·대기 시간 상수, 풀 대기 초과는 503 `BUSY`(전에는 "연결이 끊겨" `DB_UNAVAILABLE`) |
| `src/services/report.py` | QRY-31·33을 "가계부·기간으로 먼저 좁힌 라인(MATERIALIZED CTE) → 계정·태그와 묶기"로 |
| `docs/moa_spec.xlsx` | Test 시트 실제 결과·통과 여부 30개, 실행 방법·파일 경로를 구현에 맞춤, Query 시트 QRY-31·33 SQL 갱신 |
| `docs/moa_user-scenario.md` | 파일·실행 명령(4.5), 성능 표(4.4), 화면 목록, 제출 전 확인 목록, "구현하면서 달라진 점" |
| [2026-12-16-09-demo-scenario.md](2026-12-16-09-demo-scenario.md) | 발표용 시연 대본(약 12분) |
| [2026-12-16-09-demo-rehearsal-log.md](2026-12-16-09-demo-rehearsal-log.md) | 리허설 실제 출력 |

## 발견하고 고친 것

1. **실서버 동시 요청에서 503** (TEST-23): 반대 방향 이체 80건을 실제 uvicorn에 동시에 보내면 26~31건이 `couldn't get a connection after 5.00 sec`로 503. pytest(TestClient)에서는 재현되지 않았다.
   - 원인: 동기 의존성 `get_conn`이 스레드 풀(40개)에서 풀 연결(10개)을 기다린다. 대기 요청 30개가 스레드를 모두 차지하면, 연결을 가진 요청이 끝날 스레드를 얻지 못해 5초 동안 멈춘다(스레드 풀 기아). DB 세션은 모두 idle이었다.
   - 수정: async 의존성으로 바꿔 이벤트 루프에서 세마포어로 줄을 세우고, 연결을 얻은 요청만 스레드를 쓴다. 80건 모두 201(3회 반복).
2. **큰 가계부에서 느린 계획** (TEST-24~26, 전표 21.6만 건):
   - `random_page_cost` 기본 4 → 가계부 1의 목록·합계가 `journal_line` 전체 병렬 스캔(41ms). 1.1로 8.6ms.
   - QRY-31(월 비용 집계)을 moa_app(RLS)으로 실행하면 54ms(RLS 없으면 2ms): 지난달 CTE가 시스템 계정(모든 가계부가 공유)에서 시작해 `idx_line_account`로 전 가계부 라인을 훑고 RLS로 버렸다. 기간으로 먼저 좁히는 MATERIALIZED CTE로 1.5ms. QRY-33(태그별)도 같은 문제(60ms → 3ms).

## 성능 결과 (5회 중앙값, PostgreSQL 16.15)

가계부 1 (전표 약 2,680개)

| 질의 | IDX-01 없음 | IDX-01 있음 |
|---|---|---|
| QRY-25 전표 목록 첫 페이지 (2026-01~11, 최신순 20개) | Index Only Scan on uq_entry_reverses, Index Scan on uq_entry_ledger, **19.75ms**, 15,262 buffers | Bitmap Heap Scan, Bitmap Index Scan on idx_entry_ledger_date, Index Only Scan on uq_entry_reverses, **8.60ms**, 14,379 buffers |
| QRY-31 월 비용 대분류 집계 (2026-10) | Index Scan on uq_entry_ledger, **4.25ms**, 2,123 buffers | Index Only Scan on idx_entry_ledger_date, **0.97ms**, 1,267 buffers |
| QRY-26 키워드 'GS25' + 23개월 | Index Only Scan on uq_entry_reverses, Index Scan on uq_entry_ledger, **4.76ms**, 2,062 buffers | Bitmap Heap Scan, Bitmap Index Scan on idx_entry_ledger_date, Index Only Scan on uq_entry_reverses, **2.04ms**, 1,258 buffers |

| 같은 질의를 | RLS 없음 (moa_audit) | RLS 적용 (moa_app, user 2) |
|---|---|---|
| QRY-25 전표 목록 첫 페이지 (2026-01~11, 최신순 20개) | 8.23ms | 9.62ms |
| QRY-31 월 비용 대분류 집계 (2026-10) | 1.01ms | 1.48ms |

perf 가계부 (전표 170개)

| 질의 | IDX-01 없음 | IDX-01 있음 |
|---|---|---|
| QRY-25 전표 목록 첫 페이지 (2026-01~11, 최신순 20개) | Index Only Scan on uq_entry_reverses, Index Scan on uq_entry_ledger, **4.22ms**, 2,425 buffers | Index Only Scan on uq_entry_reverses, Index Scan on idx_entry_ledger_date, **1.02ms**, 1,277 buffers |
| QRY-31 월 비용 대분류 집계 (2026-10) | Index Scan on uq_entry_ledger, **2.79ms**, 1,215 buffers | Index Only Scan on idx_entry_ledger_date, **0.23ms**, 218 buffers |
| QRY-26 키워드 'GS25' + 23개월 | Index Only Scan on uq_entry_reverses, Index Scan on uq_entry_ledger, **2.73ms**, 1,145 buffers | Bitmap Heap Scan, Bitmap Index Scan on idx_entry_ledger_date, Index Only Scan on uq_entry_reverses, **0.35ms**, 318 buffers |

| 같은 질의를 | RLS 없음 (moa_audit) | RLS 적용 (moa_app, user 1253) |
|---|---|---|
| QRY-25 전표 목록 첫 페이지 (2026-01~11, 최신순 20개) | 1.01ms | 1.33ms |
| QRY-31 월 비용 대분류 집계 (2026-10) | 0.22ms | 0.46ms |

## 검증

- `uv run pytest -q` → 72 passed
- `run_concurrent.py all` → 7종 모두 기대대로 (cross-transfer는 3회 반복)
- 시연 리허설(`demo_run.py`) → SC-01~12 기대한 상태 코드·메시지. TEST-11 ②(서버 `kill -9`)는 시연 DB에서 수동으로: 대기 중 `idle in transaction` 1개 → kill 후 moa_app 세션 0, 재시작 후 잔액·전표 수 그대로
- `tests/sql/violations_*.sql` → 모든 시도 거부, 기준값 그대로
- ERD의 테이블·컬럼 이름이 구현 DB(10개 테이블, 71개 컬럼)와 같은지 대조

## 남은 것 (선택)

- `docs/moa_user-scenario.md` 3장 실행 예시의 금액·전표 번호는 설계 단계 값 그대로다(시드를 다시 만들어 금액이 다름). 실제 값은 시연 문서·Test 시트에 있다. 원하면 예시 블록을 리허설 값으로 바꾼다.
- Mac에 이미 있는 DB에는 `0004_tuning.sql`이 자동 적용되지 않는다(초기화 스크립트는 빈 볼륨에서만 실행): `docker compose exec -T db psql -U moa_owner -d moa -f - < migrations/0004_tuning.sql` 또는 `docker compose down -v && docker compose up -d`.
