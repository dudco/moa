# 서버 배포: 서버의 PostgreSQL + 앱 컨테이너

- 상태: 준비 완료 (2026-12-16). 로컬 PostgreSQL 16 새 클러스터에서 처음부터 실행해 확인
- 구성: DB는 이미 있는 PostgreSQL 16 서버(`203.252.136.17:15433`)의 DB `dudco`. **superuser·CREATEROLE이 없는 `dudco` 계정 하나로**, 그 DB 안에 스키마 `moa`를 만들어 설치한다(계정 하나 방식). 앱은 Docker(`network_mode: host`) 또는 uv로 포트 **62149**

## 바뀐 파일

| 파일 | 내용 |
|---|---|
| `migrations/0001_roles.sql` | `-v dbname=…` 으로 DB 이름 지정(기본 `moa`), `-v skip_db=1`이면 계정만 만든다 |
| `migrations/0002_schema.sql` | `-v schema=…` 으로 설치할 스키마 지정(기본 `public`). 보안 함수의 `search_path`도 그 스키마로 |
| `tools/init_server_db.sh` | DB가 없으면 새 DB(public)에, **있으면 그 DB에 스키마 `MOA_DB_SCHEMA`(기본 moa)를 만들어** 설치. 계정 4개 → 0002 → 0003 시연 데이터(`MOA_SEED=1`) → 튜닝. `moa_owner`나 같은 이름 스키마가 이미 있으면 멈춘다 |
| `docker-compose.prod.yml` | 앱만. `network_mode: host`라 컨테이너의 localhost = 서버 (pg_hba 수정 불필요) |
| `.env.example` | 환경변수 예시 (로컬·서버 공용, `cp .env.example .env.prod` 후 채움. `.env.prod`는 git 제외) |
| `src/config.py`, `src/main.py` | `MOA_COOKIE_SECURE`: 세션 쿠키 Secure 여부. 기본은 prod 켬. HTTPS 없이 `http://서버:62149`로 접속하면 0 |

## 계정 하나 방식 (dudco)

원래 설계는 DB 계정 4개(moa_owner·app·batch·audit)로 권한을 나눈다. `dudco`는 superuser도 CREATEROLE도 없어 계정을 만들 수 없으므로 `MOA_DB_URL`이 있으면 다음처럼 바꿔 설치한다 (`0002_schema.sql -v single_account=true`).

| 원래 (계정 4개) | 계정 하나 방식 |
|---|---|
| 앱은 moa_app으로 접속, RLS 적용 | 앱도 dudco(테이블 소유자)로 접속. `FORCE ROW LEVEL SECURITY`로 소유자에게도 RLS 강제, 정책 25개 대상은 `PUBLIC` |
| moa_batch·moa_audit는 `BYPASSRLS` | 접속 시 `application_name=moa_rls_bypass`인 연결만 모든 행 (테이블마다 우회 정책 1개, 원래 정책도 이 경우 먼저 true) |
| SECURITY DEFINER 함수는 소유자 권한(RLS 미적용)으로 실행 | 함수에 `SET application_name = 'moa_rls_bypass'`를 붙여 함수 안에서만 우회 (끝나면 원래 값) |
| moa_audit는 읽기 전용 계정 | 감사 연결에 `default_transaction_read_only=on` |
| 0004: `ALTER DATABASE … random_page_cost` | 앱 접속 옵션 `random_page_cost=1.1` (DB 설정은 안 바꿈) |
| 열 단위 GRANT (balance·password_hash 보호) | **없음** — 소유자라 모든 열에 접근 가능. 원장 추가 전용·잔액 계산·차대 균형은 트리거가 그대로 지킨다 |

앱은 `MOA_DB_URL` 하나로 세 연결(앱·배치·감사)을 만든다(`src/config.py`). 약해지는 점: 앱 코드가 스스로 `application_name`을 바꾸면 RLS를 피할 수 있다(원래는 DB 계정이 달라 불가능). 앱 코드는 바꾸지 않으므로 시연·과제 범위에서는 같은 결과를 낸다.

## 순서 (서버에서)

```bash
# 0) 앱 서버에 psql 클라이언트(16)와 Docker 설치 (DB 서버는 이미 있음)
git clone https://github.com/dudco/moa.git && cd moa

# 1) 환경변수: MOA_DB_URL 의 비밀번호, MOA_SECRET_KEY 를 채운다
cp .env.example .env.prod && vi .env.prod   # MOA_ENV=prod, MOA_APP_PORT=62149 로

# 2) MOA 설치 (한 번만): dudco DB에 스키마 moa + 시연 데이터. psql 클라이언트(16)가 있어야 한다
set -a; . ./.env.prod; set +a
bash tools/init_server_db.sh
#    → 계정 하나 방식: dudco@dudco 에 스키마 "moa" 를 만들어 설치 … 사용자 5명, 가계부 2개, 전표 2680건

# 3) 앱 실행
docker compose -f docker-compose.prod.yml --env-file .env.prod up -d --build
#    Docker 없이: uv sync --frozen && set -a && . ./.env.prod && set +a &&
#                 uv run uvicorn src.main:app --host 0.0.0.0 --port 62149

# 4) 정기 거래 (cron, 매일 00:10)
# 10 0 * * * cd /srv/moa && docker compose -f docker-compose.prod.yml --env-file .env.prod run --rm app uv run --no-sync python -m src.jobs.recurring >> logs/recurring.log 2>&1
```

접속: `http://서버주소:62149` (방화벽에서 62149 열기). 시연 계정은 README의 시드 계정, 비밀번호 `moa1234!`.

## 주의

- 시드 계정 비밀번호(`moa1234!`)는 공개 저장소에 있다. 시연이 끝나면 `MOA_SEED=0`으로 다시 만들거나 계정 비밀번호를 바꾼다.
- HTTPS 프록시(nginx·Caddy)를 앞에 두면 `MOA_COOKIE_SECURE=1`, `MOA_APP_HOST=127.0.0.1`.
- 시연에서 장애 주입(SC-09)을 보여 주려면 `MOA_TEST_MODE=1`로 띄우고, 끝나면 0으로 되돌린다.
- MOA만 처음부터 다시 (dudco의 다른 내용은 그대로): `psql "$MOA_DB_URL" -c 'DROP SCHEMA moa CASCADE'` 후 2)부터.
- superuser가 있는 서버라면 `MOA_DB_URL`을 비우고 계정 4개 방식(새 DB 또는 기존 DB의 스키마)으로 설치할 수 있다. `tools/init_server_db.sh` 머리말 참고.
- 앱 이미지 빌드는 `ghcr.io/astral-sh/uv`와 PyPI에 접속할 수 있어야 한다.

## 확인 (2026-12-16, 컨테이너의 새 PostgreSQL 16 클러스터)

- 계정 하나 방식: superuser·CREATEROLE·BYPASSRLS 모두 없는 계정 `dudco2`(비밀번호에 `@ : /` 포함, URL 인코딩)가 소유한 DB에 `public.account`·`public.notes`를 먼저 만들어 둠
  - `init_server_db.sh` → 스키마 `moa`에 테이블 10, 정책 34(원래 25 + 우회 9), FORCE RLS 9. 사용자 5명·가계부 2개·전표 2,680건. `public` 내용 그대로
  - 우회 없이 같은 계정으로 조회하면 전표 0건(RLS 강제), 사용자 2로 정하면 자기 가계부만, `application_name=moa_rls_bypass`면 2,680건
  - 처음에 정책 → `my_ledger_ids()` → `ledger_member` 정책 → … 무한 재귀(stack depth limit exceeded)가 나서, 원래 정책을 `CASE WHEN 우회 THEN true ELSE (원래 조건) END`로 감쌌다
  - 포트 62149, `MOA_ENV=prod`·테스트 모드로 실행 → `tests.demo_run` SC-01~12가 리허설과 같은 결과(동시 요청은 이긴 쪽만 다름), 정합성 점검 0·0·0. `run_concurrent.py all` 7종 기대대로
- 계정 4개 방식(기존 DB의 스키마 / 새 DB)도 다시 확인: 정책 25개 그대로(CASE·FORCE 없음)
- `pytest -q` → 72 passed
