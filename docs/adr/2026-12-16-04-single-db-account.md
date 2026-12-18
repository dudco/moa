# ADR 2026-12-16-04. 서버 배포: DB 계정 4개 대신 계정 하나 방식

- 상태: **채택** (2026-12-16, 서버 배포에 적용)
- 관련: [서버 배포 계획](../plan/2026-12-16-10-server-deploy.md), 커밋 `c2da5a6`, `migrations/0001_roles.sql`, `migrations/0002_schema.sql`(`single_account`), `src/config.py`(`_single_account_urls`), `tools/init_server_db.sh`

## 배경

원래 설계는 DB 계정을 용도별로 4개 두고, 권한을 **DB 계정 자체**로 나눈다.

| 계정 | 쓰는 곳 | 권한 |
|---|---|---|
| `moa_owner` | 스키마 소유, migrations 적용 | 테이블 소유자 |
| `moa_app` | 웹 요청 전부 | RLS 적용, 열 단위 GRANT (원장은 SELECT·INSERT만, `balance`·`password_hash` 쓰기·읽기 불가) |
| `moa_batch` | 정기 거래 실행기 | `BYPASSRLS` |
| `moa_audit` | 관리자 정합성 점검 | `BYPASSRLS`, 읽기 전용 |

발표·시연에 쓸 서버의 PostgreSQL 16(`203.252.136.17:15433`, DB `dudco`)에서 받은 계정 `dudco`는 **superuser도 `CREATEROLE`도 없다.** 그래서 `0001_roles.sql`의 `CREATE ROLE`이 실패하고, 계정 4개 방식으로는 설치할 수 없다. `BYPASSRLS`도 줄 수 없다.

## 결정

`MOA_DB_URL`이 주어지면 **계정 하나(`dudco`)로 설치하고, 계정이 하던 구분을 접속 옵션과 정책으로 옮긴다** (`0002_schema.sql -v single_account=true`). 로컬 개발·테스트(docker compose)는 계정 4개 방식 그대로 둔다.

| 원래 (계정 4개) | 계정 하나 방식 |
|---|---|
| 앱은 `moa_app`으로 접속, RLS 적용 | 앱도 테이블 소유자 `dudco`로 접속. 9개 테이블에 `FORCE ROW LEVEL SECURITY`로 소유자에게도 RLS를 강제하고, 정책 25개의 대상은 `PUBLIC` |
| `moa_batch`·`moa_audit`는 `BYPASSRLS` | `application_name=moa_rls_bypass`인 연결만 모든 행을 본다. 테이블마다 우회 정책 1개(9개), 원래 정책도 `CASE WHEN 우회 THEN true ELSE (원래 조건) END`로 감싼다 |
| SECURITY DEFINER 함수는 소유자 권한(RLS 미적용)으로 실행 | 함수마다 `SET application_name = 'moa_rls_bypass'`를 붙여 함수 안에서만 우회한다 (끝나면 원래 값) |
| `moa_audit`는 읽기 전용 계정 | 감사 연결에 `default_transaction_read_only=on` |
| `0004_tuning`: `ALTER DATABASE … random_page_cost` | 앱 접속 옵션 `random_page_cost=1.1` (남의 DB 설정은 바꾸지 않음) |
| 열 단위 GRANT로 `balance`·`password_hash` 보호 | **없음**. 소유자라 모든 열에 접근할 수 있다 |

- 앱은 `MOA_DB_URL` 하나로 앱·배치·감사 연결 세 개를 만든다 (`src/config.py`의 `_single_account_urls`). 앱 코드(라우터·서비스)는 바꾸지 않았다.
- 설치는 기존 DB 안에 스키마 `moa`를 만들어 한다. 같은 DB의 다른 스키마와 DB 설정은 건드리지 않는다.
- 우회 표지로 `application_name`을 쓴 이유: 일반 계정은 `ALTER FUNCTION … SET`에 사용자 정의 설정(`moa.bypass` 같은)을 쓸 수 없다. `application_name`은 누구나 설정할 수 있는 내장 설정이다.
- 원래 정책을 `CASE`로 감싼 이유: 우회 정책을 `OR`로만 더하면 정책 → `my_ledger_ids()` → `ledger_member` 정책 → … 로 무한 재귀(`stack depth limit exceeded`)가 났다. `CASE`는 우회 조건을 먼저 판단해 재귀를 끊는다.

## 검토한 대안

| 대안 | 판단 |
|---|---|
| 서버 관리자에게 계정 4개와 `BYPASSRLS`를 요청 | 계정 4개 방식이 그대로 동작한다. 다만 서버 계정 권한은 이 프로젝트가 정할 수 없으므로 기본 경로로 삼지 않았다. superuser가 있는 서버용으로 남겨 둠: `MOA_DB_URL`을 비우면 `PSQL_SU`로 계정 4개 방식 설치 |
| 앱 서버에 PostgreSQL 컨테이너를 따로 띄움 | 계정 문제는 없지만, 이미 있는 서버 DB(`dudco`)를 쓰지 않게 된다 |
| RLS를 끄고 앱 코드의 조건으로 권한 처리 | 권한을 DB가 판단한다는 설계의 핵심을 버리게 되어 채택하지 않음 |

## 결과

**그대로 지키는 것**

- 원장 추가 전용(`trg_*_append_only`, 소유자의 UPDATE·DELETE도 23001), 차변 = 대변(지연 트리거), 잔액 갱신(트리거), 엄격 예산·잔액 부족(행 잠금 + 트리거)
- 가계부 격리와 역할 권한: RLS 정책 25개. 조회자의 직접 POST는 서버에서도 `403 FORBIDDEN`(`new row violates row-level security policy`)

**약해지는 것**

- **앱 코드가 스스로 `application_name`을 `moa_rls_bypass`로 바꾸면 RLS를 피할 수 있다.** 원래는 DB 계정이 달라 앱 연결로는 불가능했다. 앱 코드는 이 값을 바꾸지 않으므로 같은 결과를 내지만, 막는 주체가 DB에서 앱 코드로 한 단계 올라간다.
- 열 단위 GRANT가 없어 같은 계정으로 `account.balance`를 직접 UPDATE하거나 `password_hash`를 읽을 수 있다. 잔액 직접 수정은 관리자 정합성 점검(저장 잔액 ↔ 원장 합계)이 잡아낸다.
- 정책 수는 34개(원래 25 + 우회 9)가 된다.

## 확인

- 새 PostgreSQL 16 클러스터에서 superuser·CREATEROLE·BYPASSRLS가 모두 없는 계정으로 설치: 테이블 10, 정책 34, FORCE RLS 9, 전표 2,680건. 우회 없이 같은 계정으로 조회하면 전표 0건, 사용자 2로 정하면 자기 가계부만, 우회 연결이면 2,680건 (서버 배포 계획의 "확인" 절)
- 같은 방식으로 `tests.demo_run` SC-01~12가 리허설과 같은 결과, `run_concurrent.py all` 7종 기대대로, 정합성 점검 0·0·0
- 실제 서버(`dudco`)에서 시연 녹화(`docs/demo/videos/`): 잔액·예산 경고·검색·보고서 값이 리허설과 같고, 조회자 직접 POST 403, 정기 거래 1 → 2 → 0, 정합성 점검 0·0·0
- 계정 4개 방식(로컬)은 바뀌지 않음: 정책 25개(CASE·FORCE 없음), `pytest -q` 72 passed
