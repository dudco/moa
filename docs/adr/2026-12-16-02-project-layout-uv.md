# ADR 2026-12-16-02. 폴더 구조(migrations/·src/)와 uv 패키지 관리

- 상태: **채택** (2026-12-16 사용자 요청)
- 관련: 시나리오 4.1·4.5, Function 시트 "소스 파일" 열, REQ-21

## 배경

설계 문서는 DB 스크립트를 `roles.sql`·`schema.sql`·`seed.sql`(구현 스펙 초안에서는 `db/`), 앱 코드를 `moa/` 패키지, 의존성을 `requirements.txt`(`pip install -r`)로 적었다.

## 결정

1. **DB 스크립트는 `migrations/`**에 두고, 실행 순서를 파일 이름 번호로 드러낸다.
   - `0001_roles.sql`(superuser) → `0002_schema.sql`(moa_owner) → `0003_seed.sql`(moa_owner)
   - 성능 비교용 대량 시드는 선택 실행이라 번호 순서 밖 `migrations/perf/seed_perf.sql`에 둔다.
   - 마이그레이션 도구(Alembic 등)는 쓰지 않는다. 명세서 Query 시트의 SQL과 psql 실행 절차를 그대로 유지하기 위해서다. 스키마가 바뀌면 `0004_…sql`을 추가한다.
2. **앱 코드는 `src/moa/`** (uv 기본 src 레이아웃). import 이름은 `moa` 그대로라서 `uvicorn moa.main:app`, `python -m moa.jobs.recurring` 등 설계 문서의 명령은 `uv run`만 앞에 붙이면 된다.
3. **의존성은 uv**로 관리한다. `pyproject.toml`에 선언하고 `uv.lock`을 커밋한다. `requirements.txt`는 만들지 않는다.
   - 설치: `uv sync` / 실행: `uv run uvicorn moa.main:app --reload --port 8000`
   - 테스트 도구(pytest, httpx)는 `[dependency-groups] dev`에 둔다.

## 설계 문서와의 차이

`docs/moa_user-scenario.md` 4.1·4.5와 `docs/moa_spec.xlsx` Function 시트 "소스 파일" 열은 아직 `moa/…`, `schema.sql`, `requirements.txt` 표기다. 구현 중에는 이 ADR을 기준으로 읽고, 제출 전에 설계 문서를 새 경로로 맞춘다(로드맵 7단계).

| 설계 문서 표기 | 이 저장소 |
|---|---|
| `roles.sql` / `schema.sql` / `seed.sql` / `seed_perf.sql` | `migrations/0001_roles.sql` / `0002_schema.sql` / `0003_seed.sql` / `perf/seed_perf.sql` |
| `moa/services/*.py` 등 | `src/moa/services/*.py` |
| `pip install -r requirements.txt` | `uv sync` |
| `uvicorn moa.main:app` · `python -m moa.jobs.recurring` · `pytest tests/` | 앞에 `uv run` |
