# 3단계 세부 계획·결과: 가계부·계정·전표 기록·이체

- 로드맵: [2026-12-16-01-roadmap.md](2026-12-16-01-roadmap.md) 3단계
- 상태: **완료** (2026-12-16)
- 범위: FEAT-02(가계부·구성원), FEAT-03(지갑·계정과목), FEAT-04(지출·수입), FEAT-05(이체), FUNC-05~19, 장애 주입 헤더

## 산출물

| 파일 | 내용 | 명세 |
|---|---|---|
| `src/services/ledger.py` | 가계부 생성, 구성원 목록·추가·역할 변경·제외 | FUNC-05~09, QRY-05~09 |
| `src/services/account.py` | 지갑 추가(+OPENING 전표)·목록·순자산, 분류 계정 트리·추가·비활성화 | FUNC-10~14, QRY-10~13 |
| `src/services/ledger_rules.py` | `build_lines` 유형별 분개 규칙(순수 함수), `inject_unbalanced`(테스트용) | FUNC-16 |
| `src/services/journal.py` | `prepare_lines`(QRY-14, 잠금 순서 정렬), `post_entry`, `create_entry`(Idempotency), `add_tags`, `Faults` | FUNC-17~19, QRY-14~20 |
| `src/services/budget.py` | 예산 집행 현황 QRY-29와 저장 뒤 경고 문구 (나머지는 4단계) | FUNC-18, 26 일부 |
| `src/api/ledgers.py` | `GET·POST /api/ledgers`, `GET·POST …/members`, `PATCH·DELETE …/members/{uid}` | |
| `src/api/accounts.py` | `GET·POST …/wallets`, `GET·POST …/accounts`, `POST …/accounts/{aid}/deactivate` | |
| `src/api/entries.py` | `POST …/entries` (`Idempotency-Key`, 테스트 헤더) | |
| `docker/db/20-test-db.sh` | 테스트 전용 DB `moa_test` 생성 + 스키마 적용 | |
| `tests/test_ledgers.py`, `test_entries.py`, `test_concurrency.py` | pytest 23개 추가 (전체 44개) | TEST-03~11, 23, SC-01·02·03·07·08·09·10(b)·11 |

## 결정 사항

### 테스트 전용 DB `moa_test`

- 3단계부터 테스트가 전표를 실제로 커밋하므로 개발용 `moa`와 분리했다.
- DB 볼륨을 처음 만들 때 `docker/db/20-test-db.sh`가 `moa_test`를 만들고 스키마(0002 이후, 시드 제외)를 적용한다. `MOA_TEST_DB=0`이면 생략.
- **이미 볼륨이 있는 경우** 한 번만: `docker compose exec db bash /docker-entrypoint-initdb.d/20-test-db.sh`
- pytest 세션 시작 때 `tests/conftest.py`가 moa_owner로 10개 테이블을 `TRUNCATE … RESTART IDENTITY` 하고 `0003_seed.sql`을 다시 넣는다(약 2초). 접속 DB 이름이 `moa`이면 멈춘다(개발 DB 보호).
- 접속 정보: `MOA_TEST_APP_URL`·`_BATCH_URL`·`_AUDIT_URL`·`_OWNER_URL`·`_SUPERUSER_URL`. 없으면 `localhost:5432/moa_test`와 `.env.example` 기본 비밀번호. compose의 app 서비스에는 `db:5432/moa_test`로 넣어 두었다.
- 테스트는 대부분 `fresh_ledger` 픽스처(지민 OWNER, 서준 EDITOR, 하늘 VIEWER, 현금 10,000 · 통장 1,000,000 · 카드 0인 새 가계부)를 써서 서로 영향을 주지 않는다. 예산 API는 4단계라서 예산 행은 테스트가 moa_owner로 직접 넣는다.

### API 세부 (시나리오에 없던 부분)

- `POST …/entries` 본문: `kind`(기본 EXPENSE), `entry_date`(기본 오늘), `wallet_id`, `splits[{account_id, amount}]`(지출·수입, 최대 20), `to_wallet_id`·`amount`(이체), `merchant`(50자), `description`(200자), `tags`(최대 10개, 형식은 DB `ck_tag_name`이 검사).
- 응답 201 `{entry_id, lines, balances, warnings}`. `lines`는 저장 순서(지갑 → 수익·비용, 각각 account_id 순)라 시나리오 예시와 같은 순서다.
- 같은 `Idempotency-Key` 재전송은 200 `{entry_id, replayed: true}` + `Idempotent-Replayed: true`. 다른 가계부에서 쓴 키면 409 `DUPLICATE`(내용은 알려 주지 않음). UUID가 아니면 422.
- 예산 경고: 커밋 뒤 QRY-29를 실행해 **이번 전표가 건드린 비용 대분류와 월 전체 예산** 중 WARN·OVER만 `"생활·쇼핑 85,000 / 100,000원 (85.0%)"` 형식으로 돌려준다. 대분류를 고르려고 QRY-29 SELECT에 `b.account_id`를 추가했다.
- `GET …/members`(설정 화면용 구성원 목록)를 추가했다. 명세서 Query 시트에는 없는 단순 조회(ledger_member JOIN app_user)다.
- 0행 오류 구분: 구성원 역할 변경·제외와 계정 비활성화가 0행이면 대상이 없을 때 404, 내가 OWNER가 아니거나 대상이 OWNER·자본 계정이면 403. 판정 자체는 RLS가 하고 앱은 이유만 붙인다.
- 카드 지갑의 기초 잔액은 "갚아야 할 금액"이라 OPENING 전표가 차변 자본 / 대변 카드다.
- 500 `ISOLATION_GUARD`의 메시지는 DB 트리거 문구를 그대로 쓴다: "지출 기록은 READ COMMITTED 격리 수준에서만 할 수 있습니다 (현재 repeatable read)". (명세서 TEST-08 문구와 조금 다름 → 7단계에 문서 맞춤)

### 장애 주입 (`MOA_TEST_MODE=1`에서만, 아니면 헤더 무시)

| 헤더 | 값 | 동작 |
|---|---|---|
| `X-Moa-Fault` | `unbalanced` | 첫 차변 라인을 1,000원 줄임 → COMMIT 때 지연 트리거가 422 `UNBALANCED_ENTRY` |
| `X-Moa-Fault` | `after_lines` | 라인 INSERT 직후 예외 → 500 `FAULT_INJECTED`, 롤백 |
| `X-Moa-Pause` | `after_lines:<초>`, `before_commit:<초>` | 그 지점에서 트랜잭션을 연 채 대기 (0~60초, 쉼표로 여러 개) |
| `X-Moa-Isolation` | `repeatable_read`, `serializable` | 지출 트랜잭션 격리 수준을 바꿈 → 격리 가드 500 |

## 검증 결과 (2026-12-16, 로컬 PostgreSQL 16 + moa_test)

`uv run pytest` → **44 passed** (약 19초, 3회 연속 통과)

- TEST-03: 가계부 생성 → OWNER 1행, OPENING 전표 차변 현금 100,000 / 대변 기초 순자산, 순자산 = 자산 − 카드
- TEST-04: 지출·수입·분할 분개 라인 순서·새 잔액, 생활·쇼핑 85% 경고
- TEST-05: 통장 → 카드 이체 후 순자산 그대로, 카드 월 증가·감소 표시
- TEST-06 (HTTP 동시 2건): 201 1건 + 409 "현금 잔액이 부족합니다 (현재 3000원, 필요 7000원)", 잔액 3,000
- TEST-07 (HTTP 동시 2건, before_commit:1.0): 201 1건 + 409 "엄격 예산 초과: 문화·여가 (사용 110000원 > 한도 100000원)", 사용액 95,000
- TEST-08: `X-Moa-Isolation: repeatable_read` → 500 `ISOLATION_GUARD`, 전표·잔액 그대로
- TEST-09: 태그 "이사 준비" → 422 `INVALID_TAG`, 앞 태그 "집꾸미기"까지 롤백
- TEST-10: `X-Moa-Fault: unbalanced` → 422 "…차변 합계(8000)와 대변 합계(9000)가 다릅니다", 카드 잔액 그대로
- TEST-11: ① `after_lines` 500 ③ `after_lines:4` 대기 중 `pg_terminate_backend` → 503 `DB_UNAVAILABLE`(Retry-After 1), 다음 요청 정상. ② `kill -9`는 프로세스를 죽여야 해서 시연 때 수동 확인
- TEST-23: 통장 ↔ 카드 반대 방향 이체 80건 동시 → 모두 201, 교착·503 0건, 잔액 원래대로
- SC-10 (b): 같은 키로 순차 2번, **동시 2번** 모두 전표 1개 (201 + 200 replay)
- SC-11: VIEWER 지출 403(journal_entry RLS), EDITOR 지갑 추가·구성원 초대 403, 남의 가계부 403 `NOT_A_MEMBER`, 남의 지갑 422 `INVALID_ACCOUNT`, 로그인 없이 401
- SC-01: 없는 이메일 404 "가입되지 않은 이메일입니다 (nobody@example.com)", 3단계 계정 422 트리거 문구
- uvicorn 실제 기동 + curl: 지출 201 → 같은 키 200 replay, 테스트 모드가 아니면 `X-Moa-Fault` 무시

## 시나리오와 다른 점 (7단계 문서 맞춤 목록에 추가)

- 시나리오의 동시성 도구 `tests/run_concurrent.py`·`tests/fixtures/sc07.sql`은 만들지 않고 pytest(`tests/test_concurrency.py`)로 대신했다. 시연용 스크립트가 필요하면 6~7단계에서 추가.
- 테스트는 시드의 가계부 1이 아니라 새 가계부에서 돌기 때문에 금액이 시나리오 예시와 다르다.
- 2단계 TEST-30 테스트의 쿠키 변조 방식이 가끔 실패해서(마지막 base64 글자는 패딩 비트만 바뀔 수 있음) 첫 글자를 바꾸도록 고쳤다.

## 다음 단계로 넘길 것

- 4단계: 전표 상세·검색(FUNC-23, QRY-24~26), 취소·정정(FUNC-20~22, 역분개, `X-Moa-Fault: after_reverse`), 예산 설정·복사·현황 API(FUNC-24~26), 보고서(FUNC-27~30, 34, 35).
