# MOA

복식부기 원장 기반 공유 가계부·예산 관리 시스템 (데이터베이스체제 텀프로젝트).

- 설계 문서: [docs/](docs/) — 명세서 `moa_spec.xlsx`, 시나리오 `moa_user-scenario.md`, ERD `moa_erd.pdf`
- 구현 스펙·로드맵·결정 기록: [docs/README.md](docs/README.md)

## 실행 (Docker)

```bash
cp .env.example .env          # 비밀번호 등 값 확인
docker compose up -d          # db(PostgreSQL 16) + app(FastAPI, :8000)
curl localhost:8000/healthz
# 화면: 브라우저에서 http://localhost:8000/ (시드 사용자로 로그인)
```

- DB 볼륨이 비어 있을 때 `docker/db/10-init.sh`가 `migrations/`를 번호 순서대로 적용한다
  (`0001_roles.sql` superuser → `0002_schema.sql`, `0003_seed.sql` moa_owner).
- 시드 사용자: `jimin@example.com`(OWNER) · `seojun@example.com`(EDITOR) · `haneul@example.com`(VIEWER)
  · `minho@example.com`(다른 가계부) · `admin@moa.local`(ADMIN), 비밀번호는 모두 `moa1234!`
- 처음부터 다시: `docker compose down -v && docker compose up -d`
- psql: `docker compose exec db psql -U moa_owner -d moa`

## DB 검증

```bash
# 앱을 거치지 않은 권한·규칙 위반 시도 (전부 거부되어야 함)
docker compose exec -T db psql -U moa_app -d moa < tests/sql/violations_ledger.sql
docker compose exec -T db psql -U moa_app -d moa < tests/sql/violations_budget.sql
```

## 로컬 개발 (Docker 밖에서 앱만)

```bash
uv sync
uv run uvicorn src.main:app --reload --port 8000   # http://localhost:8000/docs
```

## 테스트

테스트는 개발용 `moa`가 아니라 테스트 전용 DB `moa_test`에서 돈다. pytest가 시작할 때마다 시드 상태로 되돌린다.

```bash
docker compose up -d db                           # 볼륨을 새로 만들면 moa_test도 함께 생김
# 이미 있던 볼륨이면 한 번만:
docker compose exec db bash /docker-entrypoint-initdb.d/20-test-db.sh
uv run pytest                                     # 호스트에서 (localhost:5432/moa_test)
docker compose exec app uv run --no-sync pytest   # 또는 app 컨테이너 안에서
```

## 동시성·성능·시연 (7단계)

```bash
# 테스트 모드 서버(장애 주입·일시 정지 헤더 허용)를 따로 띄운다 — DB는 docker의 moa
MOA_TEST_MODE=1 MOA_SECRET_KEY=demo-secret-0123456789abcdef0123456789 uv run uvicorn src.main:app --port 8001

# 실서버 동시 요청 7종 (매번 새 가계부를 만들어 실행, 기대와 다르면 종료 코드 1)
MOA_URL=http://localhost:8001 uv run python tests/run_concurrent.py all

# 시연 리허설: 시드 직후 DB에서 SC-01 → SC-12를 HTTP로 실행하고 실제 값을 출력 (한 번만)
MOA_URL=http://localhost:8001 uv run python -m tests.demo_run > demo_log.md

# 성능 비교: 대량 데이터(약 3분) → 인덱스·RLS 전후 EXPLAIN
docker compose exec -T db psql -U moa_owner -d moa -v ON_ERROR_STOP=1 -f - < migrations/perf/seed_perf.sql
uv run python -m tests.explain_compare --ledger 1 --markdown
```

- 이미 있던 DB 볼륨에는 `migrations/0004_tuning.sql`이 자동으로 들어가지 않는다. 한 번 실행:
  `docker compose exec -T db psql -U moa_owner -d moa -f - < migrations/0004_tuning.sql`
- 시연 대본: [docs/plan/2026-12-16-09-demo-scenario.md](docs/plan/2026-12-16-09-demo-scenario.md)

## 서버 배포 (서버의 PostgreSQL 사용)

DB 컨테이너 없이 이미 있는 PostgreSQL을 쓴다. superuser가 없어도 DB 소유 계정 하나(`MOA_DB_URL`)로 그 DB 안에 스키마 `moa`를 만들어 설치한다(기존 내용은 그대로). 자세한 순서는 [docs/plan/2026-12-16-10-server-deploy.md](docs/plan/2026-12-16-10-server-deploy.md).

```bash
cp .env.prod.example .env.prod                   # MOA_DB_URL(dudco 계정·비밀번호)·키·포트(62149)
set -a; . ./.env.prod; set +a
bash tools/init_server_db.sh                     # 계정 + 스키마 moa + 시연 데이터 (한 번만)
docker compose -f docker-compose.prod.yml --env-file .env.prod up -d --build
```

## 정기 거래 배치

```bash
uv run python -m src.jobs.recurring --date 2026-11-25                      # 호스트에서
docker compose exec app uv run --no-sync python -m src.jobs.recurring      # 컨테이너에서 (오늘 기준)
```

## 시드 다시 만들기

```bash
uv run --with argon2-cffi python tools/gen_seed.py > migrations/0003_seed.sql
```
