# 1단계 세부 계획·결과: DB 스키마와 Docker 환경

- 로드맵: [2026-12-16-01-roadmap.md](2026-12-16-01-roadmap.md) 0·1단계
- 상태: **완료** (2026-12-16)
- 관련 결정: [ADR 2026-12-16-02](../adr/2026-12-16-02-project-layout-uv.md) 폴더 구조, [ADR 2026-12-16-03](../adr/2026-12-16-03-isolation-guard-sqlstate.md) 오류 코드

## 목표

빈 PostgreSQL 16에서 `migrations/`만으로 설계 문서의 DB(테이블 10 · 트리거 8 · RLS 정책 25 · 보안 함수 5 · GRANT · 인덱스)와 시드 데이터를 재현하고, 앱 없이 psql만으로 원장 규칙·권한·동시성이 DB에서 강제되는지 확인한다.

## 산출물

| 파일 | 내용 |
|---|---|
| `docker-compose.yml`, `Dockerfile`, `.env.example`, `.dockerignore` | db(`postgres:16`) + app(FastAPI, uv). 볼륨이 비어 있을 때만 마이그레이션 적용 |
| `docker/db/10-init.sh` | `0001` superuser → 나머지 `NNNN_*.sql` moa_owner, `MOA_SEED=0`이면 시드 생략 |
| `migrations/0001_roles.sql` | 계정 4개, DB `moa`, CONNECT 권한, moa_audit 기본 읽기 전용, lock_timeout 3s |
| `migrations/0002_schema.sql` | 스키마 전체 (아래 설계 메모) |
| `migrations/0003_seed.sql` | `tools/gen_seed.py`로 생성. 직접 고치지 않는다 |
| `tools/gen_seed.py` | 결정적 시드 생성기 (잔액 ≥ 0, 엄격 예산 한도를 흉내 내며 생성) |
| `tests/sql/violations_ledger.sql`, `violations_budget.sql` | moa_app으로 규칙·권한 위반 시도 (SC-11) |
| `src/main.py` | compose 확인용 `/healthz`만 (2단계에서 확장) |

## 설계 메모 (설계 문서에 없던 세부 결정)

- `my_ledger_ids(p_min_role DEFAULT 'VIEWER')`: 세션 사용자(`app_uid()`)가 그 역할 이상인 가계부 id. 정책은 `ledger_id IN (SELECT my_ledger_ids('OWNER'))` 형태. SECURITY DEFINER라서 ledger_member 정책의 재귀를 피한다.
- RLS 정책 25개 = ledger 2 · ledger_member 4 · account 3 · journal_entry 2 · journal_line 2 · tag 2 · entry_tag 2 · budget 4 · recurring_rule 4 (ERD 표 C와 칸마다 1개).
- 지연 검사 `fn_entry_check`는 전표 헤더 트리거와 라인 트리거에서 모두 호출된다(라인이 n개면 n+1번). 커밋된 전표에 라인을 덧붙이는 시도도 커밋 때 잡힌다.
- 엄격 예산은 대분류 예산과 **월 전체 엄격 예산**(account_id NULL, is_strict) 둘 다 검사한다. 정기 지출·역분개는 제외.
- 격리 가드는 모든 비정기 지출 라인에 적용한다(엄격 예산이 없는 달도). 앱 설정 오류를 일찍 드러내기 위해서다.
- `fn_account_guard`는 UPDATE 때 가계부·상위·유형·지갑 종류 변경도 막는다(`account_immutable`).
- 오류 메시지는 화면에 그대로 쓸 수 있는 한국어. 예: `현금 지갑 잔액이 부족합니다 (현재 43750원, 필요 45750원)`.

## 시드 데이터 설계

| 항목 | 값 |
|---|---|
| 시스템 계정 1~28 | 비용 대분류 1~8 (식비, 주거·통신, 교통, 생활·쇼핑, 문화·여가, 건강·의료, 교육, 경조사·선물), 수익 대분류 9~11, 비용 소분류 12~25 (12 외식, 13 장보기, 14 카페·간식, 15 관리비, 16 통신비, 17 대중교통, 18 택시, 19 주유·주차, 20 의류·미용, 21 생필품, 22 여행, 23 구독·OTT, 24 영화·공연, 25 병원·약국), 수익 소분류 26 정기급여 · 27 상여금 · 28 이자 |
| 가계부 계정 | 101 현금 지갑 · 102 국민 생활비통장 · 103 신한카드 · 104 비상금 적금 · 105 기초 순자산 / 201 민호 현금 · 202 토스뱅크 · 203 기초 순자산 |
| 예산 | 가계부 1, 2025-01 ~ 2026-11 매월 6개 (월 전체 5,500,000 · 식비 · 주거·통신 · 교통 · 생활·쇼핑 · 문화·여가 1,400,000 **엄격**). 2026-11은 budget_id 133~138 (시나리오와 같음) |
| 정기 규칙 | 1 지민 월급 · 2 서준 월급(각 3,500,000, 25일) · 3 넷플릭스(2025년만, 비활성) · 4 휴대폰 2회선(89,000, 15일). 다음 실행일 2026-11-25 / 2026-11-15 |
| 전표 | 2,680개 (가계부 1: 2,660, 가계부 2: 20), 모두 2라인 → 라인 5,360. 가계부 1 마지막 날짜 2026-11-07, 다음 entry_id 2681 |

**시나리오 예시 금액과 다른 점**: 원본 `seed.sql`이 없어서 금액은 새로 만들었다. 예를 들어 2026-11-07 기준 현금 지갑은 89,500원(시나리오 545,100원), 11월 문화·여가 사용액도 다르다. 시나리오 문서 6장 체크리스트대로, 7단계에서 실제 실행값으로 예시를 고친다.

## 검증 결과 (2026-12-16, 로컬 PostgreSQL 16.15 + `docker compose`의 postgres:16)

- 빈 DB에 0001 → 0002 → 0003 적용 성공. 정책 25 · 사용자 트리거 8 · 테이블 10. 시드 적용 약 3초.
- docker compose: db 컨테이너 첫 기동 때 `apply 0002`, `apply 0003` 후 healthy, moa_app으로 조회 확인. (app 이미지 빌드는 작업 환경의 네트워크 제한으로 확인하지 못함 → Mac에서 확인 필요)
- QRY-40 잔액 대조 0행, QRY-41 불균형 0행, QRY-42 시산표 차이 0 (가계부 1·2·전체).
- `violations_ledger.sql` 17개 시도, `violations_budget.sql` 7개 시도가 모두 기대대로 거부·0행. 끝난 뒤 전표 수·잔액 그대로.
- 소유자 계정의 `UPDATE journal_line` → append-only 트리거가 거부.
- 동시성 (두 연결을 Barrier로 동시에 실행):
  - SC-07 현금 동시 지출: 1건 성공, 1건 `23514 ck_account_balance`.
  - SC-08 엄격 예산 잔여 20,000원에 15,000원 두 건(카드·통장): 1건 성공, 1건 `strict_budget` "사용 1410000원 > 한도 1400000원". 사용액 1,395,000.
  - REPEATABLE READ 지출: `55000 isolation_guard`.
  - 같은 request_id 두 번: 1건 성공, 1건 `23505 uq_entry_request`.
  - 같은 전표 동시 역분개: 1건 성공, 1건 `23505 uq_entry_reverses`.
  - moa_batch 정기 전표: `ON CONFLICT … uq_entry_recurring DO NOTHING` 두 번째 0행, next_run_date 갱신 권한 확인. moa_audit INSERT는 읽기 전용으로 거부.

## 다음 단계로 넘길 것

- 동시성 확인은 임시 스크립트로 했다. 7단계 `tests/run_concurrent.py`(HTTP)와 별도로, 2단계 pytest에 DB 수준 동시성 테스트로 옮긴다.
- Starlette `TestClient`가 httpx 사용 경고를 낸다 → 2단계에서 테스트 클라이언트 의존성 확인.
