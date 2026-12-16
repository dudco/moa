# 서버 배포: 서버의 PostgreSQL + 앱 컨테이너

- 상태: 준비 완료 (2026-12-16). 로컬 PostgreSQL 16 새 클러스터에서 처음부터 실행해 확인
- 구성: DB는 서버에 직접 설치한 PostgreSQL(DB 이름 `dudco`), 앱은 Docker(`network_mode: host`) 또는 uv로 포트 **62149**

## 바뀐 파일

| 파일 | 내용 |
|---|---|
| `migrations/0001_roles.sql` | `-v dbname=…` 으로 DB 이름을 정할 수 있음 (없으면 `moa`). 다른 SQL에는 DB 이름이 없다 |
| `tools/init_server_db.sh` | 서버 PostgreSQL에 계정 4개 + DB 생성 → 0002 스키마 → 0003 시연 데이터(`MOA_SEED=1`) → 0004 튜닝. 이미 DB나 `moa_owner`가 있으면 멈춘다 |
| `docker-compose.prod.yml` | 앱만. `network_mode: host`라 컨테이너의 localhost = 서버 (pg_hba 수정 불필요) |
| `.env.prod.example` | 서버용 환경변수 예시 (`.env.prod`는 git 제외) |
| `src/config.py`, `src/main.py` | `MOA_COOKIE_SECURE`: 세션 쿠키 Secure 여부. 기본은 prod 켬. HTTPS 없이 `http://서버:62149`로 접속하면 0 |

## 순서 (서버에서)

```bash
# 0) PostgreSQL 16 설치 (Ubuntu 예: sudo apt install postgresql-16), Docker 설치
git clone https://github.com/dudco/moa.git && cd moa

# 1) 환경변수: 비밀번호·키를 새로 만들어 채운다 (openssl rand -base64 32)
cp .env.prod.example .env.prod && vi .env.prod
#    MOA_*_PW 와 MOA_*_URL 안의 비밀번호를 같게 맞출 것

# 2) DB 처음 만들기 (한 번만). 시연 데이터 포함(MOA_SEED=1)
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
- DB를 처음부터 다시: `sudo -u postgres psql -c 'DROP DATABASE dudco' -c 'DROP ROLE moa_app, moa_batch, moa_audit, moa_owner'` 후 2)부터.
- 앱 이미지 빌드는 `ghcr.io/astral-sh/uv`와 PyPI에 접속할 수 있어야 한다.

## 확인 (2026-12-16, 컨테이너의 새 PostgreSQL 16 클러스터, 포트 5433)

- `init_server_db.sh` → DB `dudco`, 사용자 5명·가계부 2개·전표 2,680건. 다시 실행하면 "이미 있습니다"로 멈춤
- `MOA_ENV=prod`, `MOA_COOKIE_SECURE=0`, 포트 62149로 실행 → 로그인 200, 쿠키 Secure 아님, 가계부 목록·홈 화면 200, `/docs` 404
- `run_concurrent.py cash` (MOA_URL=http://localhost:62149) → 기대대로
- `pytest -q` → 72 passed
