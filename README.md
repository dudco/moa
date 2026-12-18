# MOA: 복식부기 원장 기반 공유 가계부·예산 관리 시스템

여러 구성원이 하나의 가계부를 함께 쓰며 수입·지출·이체를 복식부기 전표(전표 1개 + 분개 라인 2개 이상, 차변 합계 = 대변 합계)로 기록하고 월 예산을 관리하는 웹 서비스입니다(데이터베이스체제 텀프로젝트).
주요 기능은 가계부·구성원 관리, 지갑·계정과목, 지출·수입·이체·분할 기록, 역분개 정정, 거래 검색, 월 예산(엄격 예산 초과 차단), 보고서, 정기 거래 자동 생성, 잔액–원장 정합성 점검입니다.
동시 지출에 따른 잔액 음수, 예산 초과, 중복 반영, 권한 우회는 응용 코드가 아니라 PostgreSQL의 제약조건·트리거·잠금·RLS가 막습니다.

## 제출 문서

모든 제출 문서는 [docs/](docs/)에 있습니다(`slides/` 폴더는 따로 두지 않습니다).

| 문서 | 파일 |
|---|---|
| 사용자 시나리오 | [docs/moa_user-scenario.md](docs/moa_user-scenario.md) |
| ERD | [docs/moa_erd.pdf](docs/moa_erd.pdf) |
| 명세서 (요구사항·기능·함수·질의·테스트) | [docs/moa_spec.xlsx](docs/moa_spec.xlsx) |
| 최종 보고서 (XeLaTeX 원본·PDF) | [docs/moa_report.tex](docs/moa_report.tex), [docs/moa_report.pdf](docs/moa_report.pdf) |
| 발표자료 | [docs/moa_presentation.pdf](docs/moa_presentation.pdf) (원본 [docs/moa_presentation.pptx](docs/moa_presentation.pptx)) |
| 보고서 그림 (시연 화면 캡처) | [docs/demo/images/](docs/demo/images/) |
| 시연 녹화 원본 (단계별 클립·전체 영상) | [docs/demo/videos/](docs/demo/videos/) |
| SQL: 테이블·제약조건·인덱스·트리거·RLS | [migrations/0002_schema.sql](migrations/0002_schema.sql) (+ 플래너 설정 [0004_tuning.sql](migrations/0004_tuning.sql)) |
| SQL: 초기 데이터 (가상 데이터) | [migrations/0003_seed.sql](migrations/0003_seed.sql) |
| 응용 프로그램 소스 / 라이브러리 목록 | [src/](src/) / [pyproject.toml](pyproject.toml), [uv.lock](uv.lock) |

- 보고서는 `cd docs && xelatex moa_report.tex`(두 번 실행해 목차 갱신)로 저장소 파일만으로 다시 컴파일됩니다. 그림은 tex 기준 상대 경로(`moa_erd.pdf`, `demo/images/*.png`)로 들어 있습니다.
- 구현 스펙·로드맵·결정 기록: [docs/README.md](docs/README.md)

## 실행 환경

| 항목 | 버전 |
|---|---|
| DBMS | PostgreSQL 16 (검증 16.15). `UNIQUE NULLS NOT DISTINCT` 때문에 15 이상 필요 |
| 언어 | Python 3.12 (검증 3.12.11), HTML·CSS·JavaScript |
| 라이브러리 | FastAPI 0.168, uvicorn 0.57, Jinja2 3.1, psycopg 3.3 (+ psycopg_pool), argon2-cffi, itsdangerous / 테스트: pytest, httpx |
| 패키지 관리 | [uv](https://docs.astral.sh/uv/) (`pyproject.toml` + `uv.lock`) |
| 필요한 명령 | `psql` (클라이언트 14 이상), `git`, `uv` |

## 실행 절차

이미 있는 PostgreSQL 16(실습 서버 등)에 **DB 계정 하나**로 설치합니다. superuser나 CREATEROLE 권한은 필요 없습니다. 그 계정의 DB 안에 스키마 `moa`를 새로 만들고 그 안에만 설치하므로, 기존 테이블은 그대로 둡니다.

### 0. 준비

```bash
git clone https://github.com/dudco/moa.git
cd moa
curl -LsSf https://astral.sh/uv/install.sh | sh   # uv가 없을 때만 (설치 후 새 터미널)
uv sync                                           # Python 3.12와 라이브러리 설치 (.venv)
```

### 1. 스키마 생성

`DB=` 줄의 계정·호스트·포트·DB 이름만 자기 것으로 바꿉니다. 비밀번호는 적지 않습니다. psql이 실행될 때마다 물어봅니다(`~/.pgpass`에 두면 묻지 않습니다).

```bash
DB='postgresql://계정@호스트:5432/DB이름'
psql "$DB" -c 'CREATE SCHEMA moa'
PGOPTIONS='-c search_path=moa' psql "$DB" -v ON_ERROR_STOP=1 -q \
  -v schema=moa -v single_account=true -f migrations/0002_schema.sql
```

- 이 명령으로 테이블 10개, PK·FK·UNIQUE·CHECK 제약조건, 인덱스, 트리거 8개, RLS 정책 25개가 만들어집니다.
- `single_account=true`는 계정 하나 방식이라는 뜻입니다. 이 방식에서는 RLS를 `FORCE`로 켜서 소유자 계정에도 정책을 적용합니다.

### 2. 초기 데이터 입력

```bash
PGAPPNAME=moa_rls_bypass PGOPTIONS='-c search_path=moa' psql "$DB" -v ON_ERROR_STOP=1 -q \
  -f migrations/0003_seed.sql
```

- 가상 데이터만 들어 있습니다: 사용자 5명, 가계부 2개, 전표 2,680개.
- 시드는 여러 사용자의 행을 넣어야 해서 `application_name=moa_rls_bypass`로 접속합니다. 이 이름으로 접속한 세션은 RLS를 우회하며, 배치·감사 연결도 같은 방식을 씁니다.

| 시드 사용자 (비밀번호 모두 `moa1234!`) | 역할 |
|---|---|
| `jimin@example.com` 김지민 | 가계부 1 OWNER |
| `seojun@example.com` 박서준 | 가계부 1 EDITOR |
| `haneul@example.com` 김하늘 | 가계부 1 VIEWER |
| `minho@example.com` 이민호 | 가계부 2 OWNER (권한 격리 확인용) |
| `admin@moa.local` 운영자 | 시스템 관리자 ADMIN |

### 3. 접속 정보 설정

```bash
cp .env.example .env
```

`.env`에서 다음 두 값을 채웁니다. `.env`는 `.gitignore`에 있어 git에 올라가지 않습니다.

- `MOA_DB_URL=postgresql://계정:비밀번호@호스트:5432/DB이름`
  - 비밀번호에 `@ : / # ? %`가 있으면 `%XX`로 바꿔 적습니다(예: `@` → `%40`).
- `MOA_SECRET_KEY=` 세션 쿠키 서명 키. `openssl rand -base64 32`의 출력을 넣습니다.

그다음 `.env`를 현재 셸에 읽어 들입니다.

```bash
set -a; . ./.env; set +a
```

### 4. 프로그램 실행

```bash
uv run uvicorn src.main:app --host 0.0.0.0 --port 8000
```

- 브라우저에서 `http://localhost:8000`(서버라면 `http://서버주소:8000`)에 접속해 `jimin@example.com` / `moa1234!`로 로그인합니다.
- `MOA_ENV=dev`이면 API 문서도 열립니다: `http://localhost:8000/docs`
- 처음부터 다시 하려면 `psql "$DB" -c 'DROP SCHEMA moa CASCADE'`를 실행한 뒤 1단계부터 반복합니다.

### (대안) Docker로 한 번에

PostgreSQL이 없는 PC에서는 Docker Compose가 PostgreSQL 16 컨테이너와 앱을 함께 띄웁니다. 방식은 계정 4개 방식입니다(`moa_owner`·`moa_app`·`moa_batch`·`moa_audit`).

- 빈 볼륨이면 `docker/db/10-init.sh`가 `migrations/0001`~`0004`를 순서대로 적용합니다. 이 과정에 스키마 생성과 초기 데이터 입력이 포함됩니다.
- 준비: `.env`에서 "DB 방식 B"의 비밀번호 5개와 `MOA_SECRET_KEY`를 채우고, `MOA_DB_URL`은 비웁니다.

```bash
cp .env.example .env
docker compose up -d                  # db(PostgreSQL 16, :5432) + app(FastAPI, :8000)
curl localhost:8000/healthz           # {"status":"ok"}
docker compose down -v && docker compose up -d   # 처음부터 다시
```

## 시연 상황별 실행 방법

시연 대본: [docs/plan/2026-12-16-09-demo-scenario.md](docs/plan/2026-12-16-09-demo-scenario.md). 아래 명령은 위 실행 절차를 마친 DB에서 동작을 확인했습니다.

장애 주입 헤더(`X-Moa-Fault`, `X-Moa-Pause`)는 테스트 모드 서버에서만 동작합니다. 그래서 시연용 서버를 하나 더 띄웁니다. 같은 DB를 쓰고 포트는 8001입니다.

```bash
# 터미널 1: 테스트 모드 서버
set -a; . ./.env; set +a
MOA_TEST_MODE=1 uv run uvicorn src.main:app --port 8001
```

```bash
# 터미널 2: 로그인 쿠키 준비와 지갑 잔액 확인 함수 (이후 명령은 모두 이 터미널에서)
U=http://localhost:8001; J='Content-Type: application/json'
for u in jimin haneul; do
  curl -s -c /tmp/moa-$u.txt -H "$J" -d "{\"email\":\"$u@example.com\",\"password\":\"moa1234!\"}" $U/api/auth/signin; echo
done
curl -s -c /tmp/moa-admin.txt -H "$J" -d '{"email":"admin@moa.local","password":"moa1234!"}' $U/api/auth/signin; echo
wallets() { curl -s -b /tmp/moa-jimin.txt $U/api/ledgers/1/wallets \
  | python3 -c 'import json,sys; [print(w["name"], format(w["balance"], ",")) for w in json.load(sys.stdin)["wallets"]]'; }
wallets
```

### 1. 정상 실행과 결과 검증

- **화면:** 지민으로 로그인 → [+ 지출] 신한카드 · 식비›장보기 32,000 · [+ 계정 추가] 생활·쇼핑›생필품 30,000 → [저장]. 이어서 [거래]에서 그 전표를 열면 분개 표가 대변 62,000 = 차변 62,000입니다. [예산]에서는 원장으로 계산한 사용액을 볼 수 있습니다.
- **명령:** 분할 전표를 기록한 뒤 잔액을 확인하고, 관리자 정합성 점검을 실행합니다.

```bash
curl -s -b /tmp/moa-jimin.txt -H "$J" $U/api/ledgers/1/entries \
  -d '{"kind":"EXPENSE","wallet_id":103,"splits":[{"account_id":13,"amount":32000},{"account_id":21,"amount":30000}],"merchant":"이마트","entry_date":"2026-11-08"}'; echo
wallets                                                    # 신한카드 +62,000
curl -s -b /tmp/moa-admin.txt $U/api/admin/integrity | head -c 120; echo
```

- 정합성 점검의 기대 결과는 `"balance_mismatches":[],"unbalanced_entries":[]`입니다. 잔액이 원장 합계와 같고, 차대가 맞지 않는 전표가 없다는 뜻입니다.
- 시나리오 SC-01 → SC-12 전체를 HTTP로 재생하고 실제 값을 기록하려면 다음을 실행합니다. 시드 직후 DB에서 한 번만 실행합니다.

```bash
MOA_URL=$U uv run python -m tests.demo_run > demo_log.md
```

### 2. 동시 트랜잭션

`tests/run_concurrent.py`는 매번 새 가계부를 만듭니다. 두 사용자 세션이 `threading.Barrier` 뒤에서 실제 서버로 동시에 요청하고, 결과가 기대와 다르면 종료 코드 1로 끝납니다. 몇 번이든 다시 실행할 수 있습니다.

```bash
MOA_URL=$U uv run python tests/run_concurrent.py cash            # 잔액 10,000원 지갑에 7,000원 지출 2건 동시
MOA_URL=$U uv run python tests/run_concurrent.py strict          # 엄격 예산 잔여분에 동시 지출 (서로 다른 지갑)
MOA_URL=$U uv run python tests/run_concurrent.py amend           # 같은 전표를 두 사람이 동시에 수정
MOA_URL=$U uv run python tests/run_concurrent.py double-submit   # 같은 Idempotency-Key로 3번 동시 전송
MOA_URL=$U uv run python tests/run_concurrent.py cross-transfer  # 반대 방향 이체 80건 동시 (교착 0건)
MOA_URL=$U uv run python tests/run_concurrent.py all             # 위 5개 + 예산 복사·정기 거래 실행기 중복
```

각 시나리오의 기대 결과는 다음과 같습니다.

- `cash`: 201 1건, 409 `INSUFFICIENT_BALANCE` 1건. 잔액 3,000원, 전표 1개
- `strict`: 201 1건, 409 `BUDGET_EXCEEDED` 1건
- `amend`: 201 1건, 409 `ALREADY_AMENDED` 1건
- `double-submit`: 201 1건과 200(replayed) 2건. 생기는 전표는 1개
- `cross-transfer`: 80건 모두 201

### 3. 잘못된 입력

```bash
# 조회자(VIEWER) 하늘이 화면에 없는 지출 API를 직접 호출 → 403, DB의 RLS가 거부
curl -s -b /tmp/moa-haneul.txt -H "$J" $U/api/ledgers/1/entries \
  -d '{"kind":"EXPENSE","wallet_id":101,"splits":[{"account_id":14,"amount":4500}],"merchant":"메가커피"}'; echo
# 음수 금액 → 422 VALIDATION_ERROR
curl -s -b /tmp/moa-jimin.txt -H "$J" $U/api/ledgers/1/entries \
  -d '{"kind":"EXPENSE","wallet_id":101,"splits":[{"account_id":12,"amount":-5000}]}'; echo
# 정렬 값에 SQL 삽입 시도 → 422 (화이트리스트, SQL은 실행되지 않음)
curl -s -b /tmp/moa-jimin.txt "$U/api/ledgers/1/entries?sort=amount;%20DROP%20TABLE%20x"; echo
# 구성원이 아닌 가계부 조회 → 403 NOT_A_MEMBER
curl -s -b /tmp/moa-jimin.txt $U/api/ledgers/2/entries; echo
```

- **화면:** 하늘로 로그인하면 [+ 지출] 버튼이 없습니다. 개발자 도구 콘솔에서 `fetch`로 같은 POST를 보내면 403이 나고, 본문은 `new row violates row-level security policy for table "journal_entry"`입니다.
- **Docker(계정 4개 방식)에서 추가 확인:** 앱을 거치지 않고 `moa_app` 계정으로 규칙·권한 위반을 시도할 수 있습니다. 시도 내용은 잔액 직접 수정, 원장 UPDATE/DELETE, 다른 가계부 계정으로 분개, 차변·대변 동시 입력이며 모두 거부되어야 합니다.

```bash
docker compose exec -T db psql -U moa_app -d moa < tests/sql/violations_ledger.sql
docker compose exec -T db psql -U moa_app -d moa < tests/sql/violations_budget.sql
```

### 4. 실행 중 중단과 롤백

각 요청 앞뒤로 `wallets`를 실행해 잔액이 그대로인지 확인합니다.

```bash
wallets
# (a) 마지막 단계(태그) CHECK 위반: 앞 태그·헤더·라인·잔액까지 전부 롤백 → 422 INVALID_TAG
curl -s -b /tmp/moa-jimin.txt -H "$J" $U/api/ledgers/1/entries \
  -d '{"kind":"EXPENSE","wallet_id":102,"splits":[{"account_id":21,"amount":32000}],"merchant":"다이소","tags":["집꾸미기","이사 준비"]}'; echo
# (b) 서버 버그로 차변 ≠ 대변: COMMIT 순간 지연 트리거가 거부 → 422 UNBALANCED_ENTRY
curl -s -b /tmp/moa-jimin.txt -H "$J" -H 'X-Moa-Fault: unbalanced' $U/api/ledgers/1/entries \
  -d '{"kind":"EXPENSE","wallet_id":103,"splits":[{"account_id":12,"amount":9000}]}'; echo
# (c) 라인 INSERT 직후 서버 예외 → 500 FAULT_INJECTED, ROLLBACK
curl -s -b /tmp/moa-jimin.txt -H "$J" -H 'X-Moa-Fault: after_lines' $U/api/ledgers/1/entries \
  -d '{"kind":"EXPENSE","wallet_id":103,"splits":[{"account_id":12,"amount":30000}]}'; echo
wallets                                                    # 처음과 같음
```

(d) 서버 강제 종료는 다음 순서로 재현합니다.

1. 터미널 2에서 라인까지 넣은 뒤 30초 멈추는 요청을 보냅니다.

   ```bash
   curl -s -b /tmp/moa-jimin.txt -H "$J" -H 'X-Moa-Pause: after_lines:30' $U/api/ledgers/1/entries \
     -d '{"kind":"EXPENSE","wallet_id":103,"splits":[{"account_id":12,"amount":55000}],"merchant":"명륜진사갈비"}'
   ```

2. 30초 안에 터미널 1의 서버를 강제 종료합니다(`kill -9 $(lsof -ti tcp:8001 -sTCP:LISTEN)`).
3. curl은 응답을 받지 못합니다. PostgreSQL이 끊긴 연결의 트랜잭션을 abort합니다.
4. 서버를 다시 띄운 뒤 `wallets`를 실행합니다. 신한카드 잔액은 그대로입니다.

화면에서는 [+ 지출]에 태그 `집꾸미기`, `이사 준비`를 넣고 저장하면 (a)와 같은 결과가 나옵니다. 빨간 안내가 뜨고, 통장 잔액과 전표 수는 그대로입니다.

## 시연 동영상

시연 동영상은 링크 대신 저장소에 파일로 넣었습니다. GitHub에서 파일을 열면 바로 재생되고, 내려받아 볼 수도 있습니다.

- 전체 시연 (약 10분 34초, 8.5MB): [docs/demo/videos/moa-demo-full.mp4](docs/demo/videos/moa-demo-full.mp4)
- 단계별 클립 8개: [docs/demo/videos/](docs/demo/videos/)

## 기타

```bash
# API 테스트 (pytest 72개, Docker의 테스트 전용 DB moa_test 사용)
docker compose up -d db && uv run pytest

# 성능 비교: 대량 데이터(약 3분) → 인덱스·RLS 전후 EXPLAIN (Docker)
docker compose exec -T db psql -U moa_owner -d moa -v ON_ERROR_STOP=1 -f - < migrations/perf/seed_perf.sql
uv run python -m tests.explain_compare --ledger 1 --markdown

# 정기 거래 배치 (cron: 매일 00:10)
uv run python -m src.jobs.recurring --date 2026-11-25

# 시드 다시 만들기
uv run --with argon2-cffi python tools/gen_seed.py > migrations/0003_seed.sql
```

- 서버 배포(Docker로 앱만 띄우고 서버의 PostgreSQL 사용): `cp .env.example .env.prod`로 같은 예시 파일에서 시작합니다(`MOA_ENV=prod`, `MOA_APP_PORT` 등 수정). 자세한 순서는 [docs/plan/2026-12-16-10-server-deploy.md](docs/plan/2026-12-16-10-server-deploy.md), `tools/init_server_db.sh`
