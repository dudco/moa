# 서버 배포: 서버의 PostgreSQL + 앱 컨테이너

- 상태: 준비 완료 (2026-12-16). 로컬 PostgreSQL 16 새 클러스터에서 처음부터 실행해 확인
- 구성: DB는 서버에 직접 설치한 PostgreSQL. **이미 있는 DB `dudco` 안에 스키마 `moa`를 만들어** 설치한다. 앱은 Docker(`network_mode: host`) 또는 uv로 포트 **62149**

## 바뀐 파일

| 파일 | 내용 |
|---|---|
| `migrations/0001_roles.sql` | `-v dbname=…` 으로 DB 이름 지정(기본 `moa`), `-v skip_db=1`이면 계정만 만든다 |
| `migrations/0002_schema.sql` | `-v schema=…` 으로 설치할 스키마 지정(기본 `public`). 보안 함수의 `search_path`도 그 스키마로 |
| `tools/init_server_db.sh` | DB가 없으면 새 DB(public)에, **있으면 그 DB에 스키마 `MOA_DB_SCHEMA`(기본 moa)를 만들어** 설치. 계정 4개 → 0002 → 0003 시연 데이터(`MOA_SEED=1`) → 튜닝. `moa_owner`나 같은 이름 스키마가 이미 있으면 멈춘다 |
| `docker-compose.prod.yml` | 앱만. `network_mode: host`라 컨테이너의 localhost = 서버 (pg_hba 수정 불필요) |
| `.env.prod.example` | 서버용 환경변수 예시 (`.env.prod`는 git 제외) |
| `src/config.py`, `src/main.py` | `MOA_COOKIE_SECURE`: 세션 쿠키 Secure 여부. 기본은 prod 켬. HTTPS 없이 `http://서버:62149`로 접속하면 0 |

## 이미 있는 DB에 스키마로 설치할 때 (dudco)

`0002_schema.sql`은 원래 DB 하나를 혼자 쓰는 전제였다(`public` 스키마 권한 회수, `ALTER DATABASE … random_page_cost`). 다른 데이터가 있는 `dudco`에 그대로 넣으면 기존 사용자의 `public` 권한을 빼앗고 `account` 같은 같은 이름 테이블과 부딪힌다. 그래서 스크립트는 기존 DB를 만나면:

- `CREATE SCHEMA moa AUTHORIZATION moa_owner` — MOA 테이블 10개·함수·RLS 정책 25개는 모두 이 안에
- MOA 계정 4개에만 `ALTER ROLE … IN DATABASE dudco SET search_path = moa` (앱 코드·URL 수정 없음)
- 튜닝(`random_page_cost = 1.1`)도 DB 전체가 아니라 MOA 계정에만
- 기존 스키마·테이블·`public` 권한·DB 설정은 바꾸지 않는다. `GRANT CONNECT ON DATABASE dudco`만 MOA 계정에 준다

## 순서 (서버에서)

```bash
# 0) PostgreSQL 16 설치 (Ubuntu 예: sudo apt install postgresql-16), Docker 설치
git clone https://github.com/dudco/moa.git && cd moa

# 1) 환경변수: 비밀번호·키를 새로 만들어 채운다 (openssl rand -base64 32)
cp .env.prod.example .env.prod && vi .env.prod
#    MOA_*_PW 와 MOA_*_URL 안의 비밀번호를 같게 맞출 것

# 2) MOA 설치 (한 번만). dudco가 이미 있으면 스키마 moa에. 시연 데이터 포함(MOA_SEED=1)
set -a; . ./.env.prod; set +a
bash tools/init_server_db.sh
#    → 사용자 5명, 가계부 2개, 전표 2680건

# 3) 앱 실행
docker compose -f docker-compose.prod.yml --env-file .env.prod up -d --build
#    Docker 없이: uv sync --frozen && set -a && . ./.env.prod && set +a &&
#                 uv run uvicorn src.main:app --host 0.0.0.0 --port 62149

# 4) 정기 거래 (cron, 매일 00:10)
# 10 0 * * * cd /srv/moa && docker compose -f docker-compose.prod.yml --env-file .env.prod run --rm app uv run --no-sync python -m src.jobs.recurring >> logs/recurring.log 2>&1
```

접속: `http://서버주소:62149` (방화벽에서 62149 열기). 시연 계정은 README의 시드 계정, 비밀번호 `moa1234!`.

## 주의

- **5432는 외부에 열지 않는다.** 앱이 같은 서버의 localhost로 붙는다.
- 시드 계정 비밀번호(`moa1234!`)는 공개 저장소에 있다. 시연이 끝나면 `MOA_SEED=0`으로 다시 만들거나 계정 비밀번호를 바꾼다.
- HTTPS 프록시(nginx·Caddy)를 앞에 두면 `MOA_COOKIE_SECURE=1`, `MOA_APP_HOST=127.0.0.1`.
- 시연에서 장애 주입(SC-09)을 보여 주려면 `MOA_TEST_MODE=1`로 띄우고, 끝나면 0으로 되돌린다.
- MOA만 처음부터 다시 (dudco의 다른 내용은 그대로): `sudo -u postgres psql -d dudco -c 'DROP SCHEMA moa CASCADE' -c 'REVOKE ALL ON DATABASE dudco FROM moa_owner, moa_app, moa_batch, moa_audit'` → `sudo -u postgres psql -c 'DROP ROLE moa_app, moa_batch, moa_audit, moa_owner'` 후 2)부터. `DROP ROLE`이 "privileges for …" 로 실패하면 남은 권한이 다른 DB에 있는 것이니 그 DB에서도 `REVOKE`한다.
- superuser 접속 방법이 `sudo -u postgres psql`이 아니면 `PSQL_SU="psql -U postgres -h localhost"`처럼 지정한다.
- 앱 이미지 빌드는 `ghcr.io/astral-sh/uv`와 PyPI에 접속할 수 있어야 한다.

## 확인 (2026-12-16, 컨테이너의 새 PostgreSQL 16 클러스터, 포트 5433)

- 기존 DB 시험: 소유자 `dudco`인 DB `dudco`에 `public.notes`(데이터 1행)·`public.account`를 먼저 만들어 둠
- `init_server_db.sh` → 스키마 `moa`에 테이블 10·RLS 정책 25, 사용자 5명·가계부 2개·전표 2,680건. `public.notes` 데이터와 `public` 권한(PUBLIC의 CONNECT·USAGE), DB의 `random_page_cost`(4) 그대로. moa_app의 search_path=moa, random_page_cost=1.1
- 포트 62149로 실행(테스트 모드) → `tests.demo_run` SC-01~12가 리허설 로그와 같은 결과(동시 요청 순서만 다름), 정합성 점검 0·0·0. `run_concurrent.py all` 7종 기대대로
- 새 DB 경로(public)도 확인: 0001 기본값으로 DB `moa` 생성, 0002~0004 적용 후 정책 25
- `MOA_ENV=prod`, `MOA_COOKIE_SECURE=0` → 로그인 쿠키 Secure 아님, `/docs` 404. `pytest -q` 72 passed
