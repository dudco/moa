# 2단계 세부 계획·결과: 백엔드 골격

- 로드맵: [2026-12-16-01-roadmap.md](2026-12-16-01-roadmap.md) 2단계
- 상태: **완료** (2026-12-16)
- 범위: FEAT-01(가입·로그인·로그아웃), FEAT-13 일부(세션, 오류 변환, JSON 전용), FUNC-01·02·03·04·09·36·37·38

## 산출물

| 파일 | 내용 | 명세 |
|---|---|---|
| `src/config.py` | 환경변수 설정 (`MOA_*`). prod에서 `MOA_SECRET_KEY` 없으면 기동 실패 | 시나리오 4.5 |
| `src/db.py` | 계정별 연결 풀 3개(`connect(role)`), `transaction(conn, user_id, *, read_only, isolation)` | FUNC-03 |
| `src/errors.py` | 앱 예외 클래스, `from_db_error()` (SQLSTATE + 제약 이름 → 앱 예외) | FUNC-03, 시나리오 4.1 |
| `src/main.py` | `create_app()`, SessionMiddleware, JSON 전용 미들웨어(415), `translate_error` | FUNC-37 |
| `src/api/deps.py` | `get_conn`(요청당 연결), `current_user`, `ledger_member`(구성원 확인 → 403 NOT_A_MEMBER) | FUNC-36, FUNC-04 |
| `src/api/auth.py`, `src/services/auth.py` | `POST /api/auth/signup`·`signin`·`signout` | FUNC-01, 02, 38 |
| `src/api/ledgers.py`, `src/services/ledger.py` | `GET /api/ledgers` (TEST-30 확인용으로 3단계에서 앞당김) | FUNC-09 |
| `tests/conftest.py`, `test_auth.py`, `test_db.py` | pytest 21개 | TEST-01, 29 일부, 30 |

## 설계 메모

- **오류 변환은 두 단계.** `transaction()`이 `psycopg.Error`를 잡아 ROLLBACK 뒤 앱 예외로 바꿔 다시 던지고(FUNC-03 명세), `translate_error`는 앱 예외와 Pydantic 오류만 응답으로 만든다(FUNC-37). 그래서 서비스 코드는 `except InsufficientBalance`처럼 앱 예외로 분기할 수 있다(3단계 Idempotency 재전송: `Duplicate(constraint="uq_entry_request")`).
- 트리거가 던진 한국어 메시지(ADR 2026-12-16-03의 제약 이름들)는 `message`에 그대로 쓰고, 일반 CHECK·FK 위반은 "입력값을 확인하세요"와 `detail.db`로 보낸다.
- 연결은 요청당 하나(`get_conn` 의존성). 엔드포인트는 동기 `def`라서 FastAPI 스레드 풀에서 돌고, 동시 요청은 실제로 다른 DB 세션이 된다(SC-07·08·10 재현 조건).
- `transaction()`은 매번 격리 수준·읽기 전용을 연결에 다시 설정한다. 풀에서 받은 연결에 이전 요청의 REPEATABLE READ가 남지 않게 하기 위해서다. `app.user_id`는 `set_config(…, true)`라 트랜잭션이 끝나면 사라진다(테스트로 확인).
- 풀은 `check_connection`으로 끊긴 연결을 버린다. `pg_terminate_backend` 뒤 첫 요청은 503 `DB_UNAVAILABLE`, 그다음 요청은 정상(SC-09 (e)).
- 세션: 로그인할 때 `session.clear()` 후 새로 채운다(세션 고정 방지). 쿠키는 `moa_session`, HttpOnly, SameSite=Lax, Max-Age 604800, prod에서 Secure.
- 없는 이메일로 로그인해도 더미 해시를 검증해서 응답 시간으로 가입 여부가 드러나지 않게 했다.
- 테스트 클라이언트: Starlette 1.x의 `TestClient`는 `httpx2`를 쓴다. dev 의존성을 `httpx` → `httpx2`로 바꿨다(`uv.lock` 갱신).

## 검증 결과 (2026-12-16, 로컬 PostgreSQL 16.15 + 새로 만든 DB)

`uv run pytest` → **21 passed** (약 4초)

- TEST-01: 가입 201, 해시 `$argon2id$…`, moa_app의 `SELECT password_hash FROM app_user` → permission denied
- 가입: 대문자 이메일 재가입 409 `EMAIL_TAKEN`, 비밀번호 3자 422 (`detail: [{field: password, …}]`)
- 로그인: 틀린 비밀번호·없는 이메일 모두 같은 401 `SIGNIN_FAILED`, 이메일 대소문자 무시
- TEST-30: 쿠키 속성, 변조 쿠키 401, 로그아웃 204 → 401, 복사해 둔 쿠키 200(알려진 한계)
- JSON이 아닌 POST 415, 쿠키 없이 401 `NOT_AUTHENTICATED`
- RLS: 지민·민호·하늘이 각자 자기 가계부만 본다
- 오류 변환: RLS 거부 → 403, 잔액 부족 → 409, 엄격 예산 → 409, 격리 가드 → 500, 커밋 시 차대 불일치 → 422, 태그 형식 → 422 `INVALID_TAG`, 3단계 계정 트리거 문구 유지, lock_timeout 3초 → 503 `BUSY`(Retry-After 1), 연결 끊김 → 503 `DB_UNAVAILABLE` 후 다음 요청 정상
- uvicorn으로 실제 기동해 curl로 로그인 → `GET /api/ledgers` → `/docs` 200 확인

## 테스트 실행

```bash
docker compose up -d db                   # 시드가 들어간 DB
uv run pytest                             # 호스트에서 (localhost:5432)
docker compose exec app uv run --no-sync pytest   # 또는 app 컨테이너 안에서
```

테스트는 시드 데이터를 바꾸지 않는다(실패 시도는 ROLLBACK, 가입 테스트는 무작위 이메일). 가입 테스트가 만든 사용자는 남으니, 깨끗한 상태가 필요하면 `docker compose down -v && docker compose up -d`.

## 다음 단계로 넘길 것

- 3단계: 가계부·구성원·계정·지갑(FUNC-05~14), 전표 기록(FUNC-16~19)과 `Idempotency-Key`, 장애 주입 헤더(`X-Moa-Fault`, `X-Moa-Pause`, `MOA_TEST_MODE=1`에서만).
- 테스트 DB 격리: 3단계부터 전표를 실제로 커밋하는 테스트가 생긴다. 테스트 전용 DB(`moa_test`)를 만들어 매 세션 초기화하는 방식을 3단계 계획에서 정한다.
