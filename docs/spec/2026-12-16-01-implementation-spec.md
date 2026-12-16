# MOA 구현 스펙 (spec)

> 구현을 시작하기 위한 요약 스펙입니다. **정본(source of truth)은 설계 문서 3종**이고, 이 문서는 그것을 구현 단위로 묶어 정리한 것입니다. 충돌하면 설계 문서를 따르고, 이 문서를 고칩니다.
>
> - 명세서 `../moa_spec.xlsx` — REQ 22 · FEAT 13 · FUNC 38 · QRY 42 · TEST 30 · BR 12
> - 시나리오 `../moa_user-scenario.md` — SC-01 ~ SC-12, 4장 시스템 구조
> - ERD `../moa_erd.pdf` — 테이블 10개, RLS 표
>
> 작성 2026-12-16 · v0.1

## 1. 목표

여러 구성원이 함께 쓰는 복식부기 원장 기반 가계부. 원장 규칙(차대 균형·잔액·엄격 예산·append-only)과 권한(RLS 25개 정책, 계정별 GRANT)을 **PostgreSQL이 강제**하고, 앱은 트랜잭션 경계와 오류 변환만 맡는다. 데이터베이스 텀프로젝트이므로 평가의 중심은 DB 설계·SQL·트랜잭션·동시성이다.

## 2. 기술 스택 (설계 문서 기준)

| 층 | 기술 | 비고 |
|---|---|---|
| DBMS | PostgreSQL 16 | `UNIQUE NULLS NOT DISTINCT` 때문에 15 이상 필수 |
| DB 계정 | moa_owner / moa_app / moa_batch / moa_audit | `roles.sql` |
| 백엔드 | Python 3.12, FastAPI, uvicorn, psycopg 3 + psycopg_pool, argon2-cffi, itsdangerous | 동기 `def` 엔드포인트(요청마다 별도 DB 세션) |
| 패키지 관리 | uv (`pyproject.toml` + `uv.lock`) | requirements.txt 대신. ADR 2026-12-16-02 |
| 프론트엔드 | Jinja2 + 바닐라 JS `fetch` + Chart.js | ADR 2026-12-16-01 채택 |
| 테스트 | pytest + FastAPI `TestClient`, `tests/run_concurrent.py`(httpx + Barrier), psql 위반 스크립트 | |

## 3. 산출물과 디렉터리 구조

시나리오 4.1·4.5와 Function 시트 "소스 파일" 열을 따르되, 폴더 이름은 ADR 2026-12-16-02에 따라 `db/` → `migrations/`, `moa/` → `src/`로 바꾼다. 설계 문서의 `moa/services/auth.py`는 `src/services/auth.py`로 읽는다.

```
moa/                    (git 저장소, ~/Desktop/study/moa)
├─ docs/
│   ├─ moa_spec.xlsx, moa_user-scenario.md, moa_erd.pdf   설계 문서 (정본)
│   └─ spec/ · plan/ · adr/  (파일명 YYYY-MM-DD-NN-제목.md)
├─ migrations/          psql로 번호 순서대로 실행 (ON_ERROR_STOP=1)
│   ├─ 0001_roles.sql   DB·계정 4개 생성 (superuser 1회)
│   ├─ 0002_schema.sql  테이블 10 · 트리거 8 · RLS 정책 25 · 보안 함수 5 · GRANT · 인덱스
│   ├─ 0003_seed.sql    사용자 5 · 가계부 2 · 계정 36 · 전표 2,680 / 라인 5,360
│   └─ perf/seed_perf.sql   전표 약 21만 (성능 비교용, 선택. 번호 순서에 넣지 않음)
├─ src/                 앱 코드 (저장소 루트에서 `src.main:app`으로 실행)
│   ├─ main.py          앱 생성, SessionMiddleware, 예외 핸들러 (FUNC-37)
│   ├─ config.py        환경변수 설정
│   ├─ db.py            연결 풀 3개, transaction() (FUNC-03)
│   ├─ errors.py        앱 예외, DB 오류(SQLSTATE·제약 이름) → 앱 예외
│   ├─ api/             deps.py (FUNC-36) · auth · ledgers · entries · budgets · reports · admin
│   ├─ services/        auth · ledger · account · ledger_rules · journal · budget · report · recurring · admin
│   ├─ jobs/recurring.py   cron 배치 진입점 (FUNC-32)
│   ├─ pages.py, templates/, static/   Jinja2 화면 (ADR 2026-12-16-01)
├─ tests/               pytest, run_concurrent.py, sql/violations_*.sql, explain_list.sql
├─ tools/gen_seed.py    0003_seed.sql 생성기 (결정적)
├─ docker/db/10-init.sh DB 컨테이너 첫 기동 때 migrations 적용
├─ docker-compose.yml, Dockerfile   db(PostgreSQL 16) + app(FastAPI)
├─ pyproject.toml, uv.lock, .python-version   uv로 의존성 관리 (ADR 2026-12-16-02)
├─ .env.example, README.md
```

## 4. 구현 범위 (기능 → 요구사항 → 시나리오)

| 기능 | 내용 | REQ | 시나리오 | 우선순위 |
|---|---|---|---|---|
| FEAT-01 | 가입·로그인·로그아웃, 세션 쿠키 | 01, 16 | SC-01 | 필수 |
| FEAT-02 | 가계부·구성원 관리 | 02, 16 | SC-01 | 필수 |
| FEAT-03 | 계정과목·지갑(+기초 잔액 전표) | 03 | SC-01, 03 | 필수 |
| FEAT-04 | 전표 기록(지출·수입·분할), 태그, Idempotency-Key | 04, 10, 14, 15 | SC-02, 07~09 | 필수 |
| FEAT-05 | 계좌 간 이체 | 05, 14, 15 | SC-03 | 필수 |
| FEAT-06 | 전표 취소·수정(역분개) | 06, 15 | SC-10 | 필수 |
| FEAT-07 | 거래 검색·상세 | 07 | SC-05 | 필수 |
| FEAT-08 | 예산 설정·복사 | 08 | SC-04 | 필수 |
| FEAT-09 | 예산 현황·경고, 엄격 예산 | 09, 10 | SC-02, 04, 08 | 필수 |
| FEAT-10 | 보고서(손익·비용 비중·구성원·태그·재무상태) | 11 | SC-05 | 필수 |
| FEAT-11 | 정기 거래 규칙·실행기 | 12 | SC-06 | 선택 |
| FEAT-12 | 관리자(시스템 계정)·정합성 점검 | 13, 19 | SC-12 | 선택 (단 정합성 API는 필수) |
| FEAT-13 | 웹 화면·JSON API·오류 변환 | 22, 01, 16 | 전체 | 필수 |

비기능: REQ-14 동시 지출, REQ-15 원자성, REQ-16~18 DB 권한·제약, REQ-19 잔액 대조, REQ-20 성능(목록 10ms 미만), REQ-21 재현 가능한 실행.

## 5. 구현 시 지켜야 할 핵심 규칙

시나리오 4.1·4.3에서 뽑은 것. 코드 리뷰 체크리스트로도 쓴다.

1. 모든 요청은 `transaction()` 안에서 실행하고 첫 문장은 `set_config('app.user_id', …, true)`, 이어서 `SET LOCAL lock_timeout = '3s'`.
2. 서비스 계층은 **역할 판정을 하지 않는다.** 권한은 RLS·GRANT가 거부하고, 앱은 42501을 403으로 바꿀 뿐이다(구성원 여부 확인 `get_member_role`은 404/403 구분용).
3. 전표 기록은 **READ COMMITTED**. 분개 라인은 한 INSERT 문으로, "지갑(account_id 오름차순) → 수익·비용" 순서로 정렬한다(전역 잠금 순서).
4. `account.balance`는 트리거만 바꾼다. moa_app에는 그 컬럼 권한이 없다.
5. 원장은 append-only. 수정·취소는 역분개(+새 전표).
6. 중복 요청: `uq_entry_request` 23505 → 새 트랜잭션에서 기존 전표 조회 → **200 + `Idempotent-Replayed: true`**.
7. 오류 응답은 항상 `{"error", "message", "detail"}`, 변환표는 시나리오 4.1 (FUNC-37).
8. SQL은 명세서 Query 시트의 `$1` SQL을 그대로 쓴다(서버 측 Prepared Statement). ORM은 쓰지 않는다.
9. 상태를 바꾸는 API는 `application/json` 본문만 받는다(CSRF 대책). CORS는 열지 않는다.
10. `/docs`는 `MOA_ENV=dev`에서만, 장애 주입 헤더는 `MOA_TEST_MODE=1`에서만.

## 6. 이미 내린 결정 (2026-12-16)

- 메모 필드 이름은 DB·API·함수 인자 모두 `description`. 화면 라벨만 "메모".
- RLS 정책 수 = 25개(ERD 표 칸당 1개).
- TEST-14·SC-10의 관련 요구사항 = REQ-06, REQ-22.
- 격리 수준 가드 위반은 HTTP 500 `ISOLATION_GUARD`.
- IDX-03은 결번(검토 후 미생성).

## 7. 열린 항목

| 항목 | 상태 | 처리 계획 |
|---|---|---|
| 프론트엔드 스택 | 결정됨: FastAPI + Jinja2 | ADR 2026-12-16-01 |
| 격리 가드의 SQLSTATE 코드 | 결정됨: `55000` + 제약 이름 `isolation_guard` | ADR 2026-12-16-03 |
| 코드 저장 위치(git) | 결정됨 | `~/Desktop/study/moa` 로컬 git |
| 개발 PostgreSQL | 결정됨: docker compose `postgres:16` | 사용자 결정 2026-12-16 |

## 8. 완료 기준

- `uv sync` 후 `migrations/` 스크립트로 빈 DB에서 재현 가능(REQ-21, TEST-28).
- TEST-01 ~ TEST-30을 실행하고 명세서 Test 시트의 "실제 결과·통과 여부"를 채울 수 있다.
- 브라우저에서 SC-01 ~ SC-12를 시나리오 예시대로 재생할 수 있다.
