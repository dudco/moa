# 사용자 시나리오 — MOA: 복식부기 원장 기반 공유 가계부·예산 관리 시스템

| 항목 | 내용 |
|---|---|
| 팀명 | MOA |
| 팀원 (이름/학번) | 윤영채 (2019112149) |
| 제출일 | 2026-11-30 |
| 문서 버전 | v1 (복식부기 원장 + DB 수준 권한 + FastAPI Web UI) |

관련 문서는 명세서 `moa_spec.xlsx`, ERD `moa_erd.pdf`, 계정 생성 `migrations/0001_roles.sql`, DDL `migrations/0002_schema.sql`, 시드 `migrations/0003_seed.sql`·`migrations/perf/seed_perf.sql`, 플래너 설정 `migrations/0004_tuning.sql`입니다(구현 저장소 기준, 2026-12-16 갱신). 이 문서의 REQ / FEAT / FUNC / QRY / TEST 번호는 명세서와 같고, 테이블·컬럼 이름은 ERD·`schema.sql`과 같습니다.

---

## 1. 프로젝트 개요

맞벌이 부부나 생활비를 함께 쓰는 사람들은 지출을 각자 다른 곳에 적어서, 누가 어느 계좌에서 얼마를 썼는지와 예산이 얼마나 남았는지를 실시간으로 공유하지 못합니다. MOA는 여러 구성원이 하나의 가계부를 함께 쓰며 수입·지출·이체를 기록하고 월 예산을 관리하는 웹 서비스입니다. 사용자는 브라우저(PC·휴대폰)로 접속하고, 화면과 JSON API는 FastAPI 앱 하나가 제공합니다. 다음 10개 테이블로 관리합니다.

- 사용자 계정 `app_user`
- 가계부 `ledger`, 구성원·역할 `ledger_member`
- 계정과목 `account`
- 전표 `journal_entry`, 분개 라인 `journal_line`
- 태그 `tag`, 전표–태그 연결 `entry_tag`
- 월 예산 `budget`, 정기 거래 규칙 `recurring_rule`

### 1.1 복식부기 원장을 택한 이유

일반 가계부는 거래 한 건을 한 행(날짜, 금액, 계좌, 분류)으로 적는 **단식 기록**입니다. MOA는 거래 한 건을 **전표 1개 + 분개 라인 2개 이상**으로 적고, 전표마다 **차변 합계 = 대변 합계**가 되게 합니다.

| 거래 | 차변(Debit) | 대변(Credit) |
|---|---|---|
| 현금으로 점심 9,000원 | 식비>외식 9,000 (비용 증가) | 현금 지갑 9,000 (자산 감소) |
| 카드로 장보기 32,000 + 생필품 18,000 (한 번 결제) | 식비>장보기 32,000, 생활·쇼핑>생필품 18,000 | 신한카드 50,000 (갚을 돈 = 부채 증가) |
| 카드 대금 2,712,100원 납부 | 신한카드 2,712,100 (부채 감소) | 국민 생활비통장 2,712,100 (자산 감소) |
| 월급 3,800,000원 입금 | 국민 생활비통장 3,800,000 | 급여>정기급여 3,800,000 (수익) |
| 처음 등록한 현금 100,000원 | 현금 지갑 100,000 | 기초 순자산 100,000 (자본) |

이 방식을 택한 이유는 네 가지입니다.

1. **모든 거래가 같은 규칙으로 표현됩니다.** 단식 기록에서는 이체를 표현하려고 `to_account_id` 같은 예외 컬럼이 필요하고, 카드 결제와 카드 대금 납부가 이중으로 지출에 잡히기 쉽습니다. 복식부기에서는 카드가 부채 계정이라서 "결제 = 부채 증가, 납부 = 부채 감소"가 되고, 지출(비용)은 결제할 때 한 번만 잡힙니다.
2. **DB가 검사할 수 있는 불변식이 생깁니다.** "전표마다 차변 = 대변"을 지연 제약 트리거로 커밋 시점에 검사하므로, 응용 프로그램 버그로 금액이 어긋난 전표는 저장되지 않습니다.
3. **잔액을 다시 계산해 검증할 수 있습니다.** 지갑 잔액은 그 계정 분개 라인의 합계입니다. 빠른 조회를 위해 `account.balance`에 반정규화해 두지만, 언제든 원장 합계와 대조할 수 있습니다(QRY-40, QRY-42).
4. **고치지 않고 정정합니다.** 원장은 추가만 가능(append-only)하고, 수정·취소는 원 전표를 뒤집는 역분개 전표로 남깁니다. 그래서 누가 언제 무엇을 바꿨는지가 원장 자체에 보존됩니다.

가계부에 필요한 범위로 단순화한 부분도 있습니다. 결산·감가상각·발생주의(미수·미지급) 처리, 계정 코드 체계는 다루지 않습니다. 수익·비용 계정은 결산으로 마감하지 않고 기간 조회로 집계합니다.

### 1.2 권한을 DB에서 강제하는 이유

구성원 권한(VIEWER·EDITOR·OWNER)을 응용 프로그램 코드에서만 검사하면, 한 곳만 빠뜨려도 다른 사람의 가계부를 읽거나 바꿀 수 있습니다. MOA는 다음 세 겹으로 DB가 직접 막습니다.

- **행 수준 보안(RLS):** 가계부 데이터 9개 테이블에 정책 25개를 둡니다. 응용 프로그램은 트랜잭션마다 `set_config('app.user_id', …, true)`로 현재 사용자를 알려 주고, 정책이 `ledger_member`의 역할로 보이는 행과 쓸 수 있는 행을 정합니다.
- **역할 분리된 DB 계정과 컬럼 단위 권한:** `moa_app`은 원장을 UPDATE/DELETE할 권한이 없고, `account.balance`와 `app_user.password_hash` 컬럼에도 접근할 수 없습니다. DDL도 실행할 수 없습니다.
- **트리거:** 원장 수정·삭제는 소유자 계정이 시도해도 막습니다(append-only).

### 1.3 핵심 목표

동시 요청이나 비정상 종료에서도 원장의 차대 균형과 지갑 잔액의 일관성을 지킵니다. 특히 다음 네 가지 문제를 PostgreSQL의 제약조건, 트리거, 트랜잭션, 잠금, RLS로 해결합니다.

- 두 구성원이 같은 지갑에서 동시에 지출해 잔액이 음수가 되는 문제
- 동시 지출로 엄격 예산을 넘는 문제
- 같은 정기 거래나 같은 요청이 중복 반영되는 문제
- 권한 없는 구성원이 앱을 우회해 데이터를 바꾸는 문제

### 1.4 핵심 업무 규칙

전체 12개 규칙은 명세서 `0. 업무 규칙`에 있습니다.

| 규칙 | 내용 | DB에서 보장하는 방법 |
|---|---|---|
| BR-01 | 전표마다 라인 2개 이상, 차변 합계 = 대변 합계. 라인은 차변·대변 한쪽에만 금액 | 지연 제약 트리거 `trg_entry_balanced`·`trg_line_balanced`, CHECK `ck_line_amount` |
| BR-03 | 현금·은행·저축 잔액은 0원 미만 불가(카드는 제한 없음) | 라인 INSERT 트리거의 조건부 UPDATE + CHECK `ck_account_balance` |
| BR-04 | 지갑 잔액 = 원장 합계. 잔액은 트리거만 바꿀 수 있음 | `fn_line_post`(SECURITY DEFINER), 컬럼 권한, 대조 QRY-40 |
| BR-06 | 원장은 추가만 가능. 정정은 정확히 뒤집은 역분개, 원 전표당 하나 | append-only 트리거, `uq_entry_reverses`, 역분개 대칭 검사 |
| BR-09 | 엄격 예산 초과 지출은 DB가 거부(READ COMMITTED에서만 기록 허용) | 예산 행 `FOR UPDATE` 후 합계 검사, 격리 수준 가드 |
| BR-10 | VIEWER 조회, EDITOR 전표 기록(본인 명의), OWNER 계정·예산·구성원 관리. 비구성원에게는 행이 보이지 않음 | RLS 정책 25개 |
| BR-11 | 같은 request_id·같은 정기 거래 날짜는 한 번만 반영 | `uq_entry_request`, `uq_entry_recurring` |

### 1.5 범위

| 포함 | 제외 |
|---|---|
| 복식부기 전표(지출·수입·이체·기초 잔액·역분개), 분할 분개 | 결산·마감, 감가상각, 발생주의 처리 |
| 2단계 수익·비용 계정, 태그 | 다중 통화, 계정 코드 체계 |
| 월 예산(일반·엄격), 예산 복사, 집행 현황 | 주간·연간 예산, 구성원 간 정산 |
| 월 단위 정기 거래 자동 생성 | 은행·카드사 연동, 카드 내역 파일 가져오기 |
| 손익 추이·비용 비중·구성원별·태그별·재무상태 보고서 | 영수증 첨부 |
| RLS 권한 강제, 잔액–원장 대조, 시산표 | 이메일 초대 링크(가입된 이메일로 바로 추가) |
| 브라우저 Web UI(FastAPI + Jinja2 + fetch), JSON API와 OpenAPI 문서 | 모바일 네이티브 앱, 외부 공개 API 키·OAuth 로그인, 실시간 푸시(WebSocket) |

---

## 2. 사용자

| 사용자 | 설명 | 데이터 접근 범위 (DB가 강제) |
|---|---|---|
| 비회원 | 처음 방문한 사람 | `app_user` INSERT(가입)와 `auth_password_hash()` 호출(로그인)만 가능 |
| 가계부 소유자 (OWNER) | 가계부를 만든 사람. 예: 김지민 | 자기 가계부 전체 조회. 전표 기록·정정. **지갑·가계부 전용 계정·예산·정기 거래·구성원 관리, 기초 잔액 전표** 가능. 가계부당 1명 |
| 편집자 (EDITOR) | 함께 돈을 쓰는 구성원. 예: 배우자 박서준 | 소속 가계부 조회. 전표 기록·정정(작성자는 본인 명의만). 계정·예산·구성원 변경은 RLS가 거부 |
| 조회자 (VIEWER) | 현황을 보기만 하는 구성원. 예: 대학생 동생 김하늘 | 소속 가계부 **조회만**. 어떤 INSERT/UPDATE도 RLS가 거부 |
| 시스템 관리자 (ADMIN) | 서비스 운영자. `app_user.system_role = 'ADMIN'` | 시스템 수익·비용 계정(`account.ledger_id IS NULL`) 추가·비활성화. 개별 가계부의 전표는 볼 수 없음 |
| 정기 거래 실행기 (외부 시스템) | 매일 00:10 cron이 배치 `python -m src.jobs.recurring`을 `moa_batch` 계정으로 실행. 관리자 화면 [지금 실행]도 같은 함수 | RLS 우회. `recurring_rule` 조회·다음 실행일 갱신, 전표·라인 INSERT만 가능 |
| 감사 계정 (외부 시스템) | 관리자 화면 [정합성 점검]을 누르면 서버가 `moa_audit` 계정 연결로 실행 | RLS 우회, **읽기 전용**. 비밀번호 해시 컬럼은 볼 수 없음 |

한 사용자는 여러 가계부에 서로 다른 역할로 속할 수 있습니다.

**시나리오 등장인물과 시드 데이터** (`migrations/0003_seed.sql` 기준)

| user_id | 이름 | 이메일 | 역할 |
|---|---|---|---|
| 1 | 운영자 | admin@moa.local | ADMIN |
| 2 | 김지민 | jimin@example.com | 가계부 1의 OWNER |
| 3 | 박서준 | seojun@example.com | 가계부 1의 EDITOR |
| 4 | 김하늘 | haneul@example.com | 가계부 1의 VIEWER |
| 5 | 이민호 | minho@example.com | 가계부 2(민호 자취 가계부)의 OWNER. 권한 격리 확인용 |

| account_id | 계정 | 유형 | 비고 |
|---|---|---|---|
| 1~8 / 12~25 | 식비, 주거·통신, 교통, 생활·쇼핑, 문화·여가, 건강·의료, 교육, 경조사·선물 / 그 소분류 | EXPENSE | 시스템 계정(ledger_id NULL) |
| 9~11 / 26~28 | 급여, 부수입, 금융수입 / 정기급여, 상여금, 이자 | REVENUE | 시스템 계정 |
| 101 | 현금 지갑 | ASSET (CASH) | 가계부 1 |
| 102 | 국민 생활비통장 | ASSET (BANK) | 가계부 1 |
| 103 | 신한카드 | LIABILITY (CARD) | 가계부 1. 잔액 = 갚을 금액 |
| 104 | 비상금 적금 | ASSET (SAVINGS) | 가계부 1 |
| 105 | 기초 순자산 | EQUITY | 가계부 1 |
| 201~203 | 민호 현금, 토스뱅크, 기초 순자산 | | 가계부 2 |

가계부 1에는 2025-01-01 ~ 2026-11-07의 전표 2,680개(분개 라인 5,360개)가 들어 있습니다. 실행 예시의 금액·ID는 설계 단계(v1, 2026-11-30)의 시드로 SC-02 → SC-12 순서를 재생했을 때의 값입니다. 구현 단계에서 시드 생성기(`tools/gen_seed.py`)로 다시 만든 시드는 금액이 달라서, **실제 구현으로 재생한 값은 시연 시나리오 문서(`docs/plan/2026-12-16-09-demo-scenario.md`)와 명세서 Test 시트 "실제 결과"에 있습니다.** 흐름·오류 코드·메시지는 이 문서와 같습니다. 롤백된 INSERT도 IDENTITY 번호를 쓰기 때문에, 중간에 실패한 요청이 있으면 다음 ID가 건너뜁니다.

---

## 3. 시나리오

| 번호 | 제목 | 사용자 | 종류 | 관련 요구사항 |
|---|---|---|---|---|
| SC-01 | 가입하고 가계부·지갑·기초 잔액 만들기 | 김지민 | 정상 | REQ-01~03, REQ-22 |
| SC-02 | 점심·생필품·수입 기록, 분할 분개, 예산 경고 | 박서준, 김지민 | 정상 | REQ-04, REQ-09 |
| SC-03 | 카드 대금을 통장에서 이체 | 김지민 | 정상 | REQ-03, REQ-05 |
| SC-04 | 다음 달 예산 복사·조정 | 김지민 (+ 서준의 시도) | 정상 | REQ-08, REQ-09 |
| SC-05 | 거래 검색과 월간 손익·재무상태 보고서 | 김하늘 | 정상 | REQ-07, REQ-11 |
| SC-06 | 월급·통신비 자동 등록 (실행기 중복 실행) | 정기 거래 실행기, 운영자 | 정상 | REQ-12 |
| SC-07 | 현금 지갑 마지막 1만 원을 두 사람이 동시에 사용 | 김지민, 박서준 | **예외: 동시 갱신** | REQ-14 |
| SC-08 | 엄격 예산 잔여분에 동시 지출 | 김지민, 박서준 | **예외: 동시 갱신** | REQ-10 |
| SC-09 | 저장 도중 오류·차대 불일치·서버 강제 종료·DB 연결 끊김 | 박서준 | **예외: 트랜잭션 중단** | REQ-15 |
| SC-10 | 같은 전표 동시 수정, 저장 버튼 연타, 취소 | 김지민, 박서준 | **예외: 동시 갱신·중복 요청** | REQ-06, REQ-22 |
| SC-11 | 권한 없는 변경과 규칙 위반 입력을 DB가 거부 | 김하늘, 박서준, 개발자 | **예외: 권한·제약조건 위반** | REQ-16~18 |
| SC-12 | 시스템 계정 추가와 잔액–원장 정합성 점검 | 운영자 | 정상 (관리) | REQ-13, REQ-19 |

**Web UI 공통 규칙**

- 사용자는 브라우저로 `http://<서버>:8000`에 접속합니다. 화면은 FastAPI가 내려 주는 HTML(Jinja2 템플릿)입니다.
- 화면의 버튼은 JavaScript `fetch`로 같은 서버의 JSON API(`/api/...`)를 호출하고, 응답으로 화면 일부를 갱신합니다.
- 로그인하면 서버가 서명된 세션 쿠키 `moa_session`(HttpOnly, SameSite=Lax, 7일)을 발급합니다. 이후 모든 API 요청에 브라우저가 이 쿠키를 자동으로 붙입니다.
- API 처리 함수는 FUNC-03 트랜잭션 안에서 실행됩니다. 첫 문장은 `set_config('app.user_id', <세션의 user_id>, true)`입니다.
- 오류 응답은 항상 `{"error": 코드, "message": 사용자 문구, "detail": …}` 형식입니다. 화면은 `message`를 토스트나 대화상자로 보여 줍니다(HTTP 상태 표는 4.1절).
- 각 **실행 예시**는 다음 순서로 적었습니다.
  - `[화면]` 줄: 사용자가 한 조작
  - 그때 브라우저가 보낸 **요청**과 서버의 **응답**(실제로 받은 JSON, 길면 `…`로 줄임)
  - `[화면]` 줄: 화면에 나타난 결과
  - 같은 요청은 `http://localhost:8000/docs`(Swagger UI, 개발 모드)나 `curl`로 그대로 재현할 수 있습니다.

---

### SC-01. 가입하고 가계부·지갑·기초 잔액 만들기

- **사용자**: 김지민 (비회원 → OWNER)
- **상황**: 결혼 후 생활비를 합친 지민이 배우자 서준과 함께 쓸 가계부를 처음 만든다. 동생 하늘에게는 현황만 보여 주고 싶다.
- **목표**: 가계부, 지갑 4개, 기초 잔액, 구성원 2명, 전용 비용 계정을 만든다.

**진행 흐름**

1. `/signup` 화면에서 이메일·비밀번호·이름을 입력한다. 서버가 비밀번호를 argon2id로 해시해 `app_user`에 INSERT한다 (FUNC-01, QRY-01).
   - Pydantic 모델이 8자 미만 비밀번호를 422로 막는다.
   - `moa_app` 계정에는 `password_hash` 컬럼 SELECT 권한이 없다.
2. `/signin`에서 로그인한다. 보안 함수 `auth_password_hash()`로 해시를 받아 검증하고, 세션 쿠키를 발급한다 (FUNC-02, QRY-02). 사용자 없음과 비밀번호 틀림은 같은 401 문구로 응답한다.
3. 첫 화면 `/`(내 가계부)에서 [새 가계부]를 누른다. `create_ledger()` 한 번이 `ledger`, `ledger_member`(OWNER), 자본 계정 "기초 순자산"을 함께 만든다 (FUNC-05, QRY-05).
4. `/ledgers/1/settings` → [지갑] 탭에서 지갑을 기초 잔액과 함께 등록한다 (FUNC-10). 한 트랜잭션에서 다음을 실행한다.
   - `account` INSERT (QRY-10). RLS가 OWNER인지 확인한다.
   - 기초 잔액이 있으면 OPENING 전표(차변 지갑 / 대변 기초 순자산)를 기록한다 (QRY-15~16). 라인 INSERT 트리거가 잔액을 0 → 100,000으로 만든다.
5. [구성원] 탭에서 서준(EDITOR)과 하늘(VIEWER)을 이메일로 추가한다 (FUNC-06, QRY-06). 역할 선택 상자에는 EDITOR·VIEWER만 있고, API도 그 두 값만 받는다(Literal). DB의 RLS WITH CHECK가 OWNER인지 최종 판정한다.
6. [계정과목] 탭에서 "반려동물 > 사료·간식"을 추가한다 (FUNC-12, QRY-10). 3단계를 시도하면 트리거가 거부해 422가 된다.

**실행 예시** (HTTP 흐름은 새 사용자로 실제 실행한 응답. ID는 `seed.sql` 기준으로 바꿔 적음)

```http
# [화면] /signup  이메일 jimin@example.com · 비밀번호 ******** · 이름 김지민 → [가입]
POST /api/auth/signup
{"email": "jimin@example.com", "password": "moa1234!", "display_name": "김지민"}
→ 201 Created  {"user_id": 2, "display_name": "김지민"}

# (같은 이메일을 대문자로 다시 가입하면)
→ 409 Conflict  {"error": "EMAIL_TAKEN", "message": "이미 가입된 이메일입니다"}
# (비밀번호 3자)
→ 422  {"error": "VALIDATION_ERROR", "message": "입력값을 확인하세요",
        "detail": [{"field": "password", "message": "String should have at least 8 characters"}]}

# [화면] /signin → [로그인]
POST /api/auth/signin
{"email": "jimin@example.com", "password": "moa1234!"}
→ 200 OK   Set-Cookie: moa_session=eyJ1aWQiOiAyfQ==…; HttpOnly; SameSite=lax; Max-Age=604800
{"user_id": 2, "display_name": "김지민", "system_role": "USER"}
# (비밀번호가 틀리면) → 401 {"error": "SIGNIN_FAILED", "message": "이메일 또는 비밀번호가 틀립니다"}

# [화면] / → [새 가계부] "지민·서준 우리집 가계부" → [만들기]
POST /api/ledgers
{"name": "지민·서준 우리집 가계부"}
→ 201  {"ledger_id": 1, "my_role": "OWNER"}

# [화면] 설정 › 지갑 › [지갑 추가]  이름 현금 지갑 · 종류 현금 · 기초 잔액 100,000 · 기준일 2025-01-01
POST /api/ledgers/1/wallets
{"name": "현금 지갑", "wallet_type": "CASH", "opening_balance": 100000, "opening_date": "2025-01-01"}
→ 201  {"account_id": 101, "account_type": "ASSET", "balance": 100000, "opening_entry_id": 1}
# [화면] 지갑 목록에 "현금 지갑 100,000원" 추가, 기초 잔액 전표 #1(차변 현금 지갑 / 대변 기초 순자산)
# 같은 방식으로 국민 생활비통장(BANK 3,000,000), 비상금 적금(SAVINGS 5,000,000)을 추가한다
POST /api/ledgers/1/wallets
{"name": "신한카드", "wallet_type": "CARD"}
→ 201  {"account_id": 103, "account_type": "LIABILITY", "balance": 0, "opening_entry_id": null}
# [화면] 카드 행에 "부채 · 잔액은 갚아야 할 금액" 안내

# [화면] 설정 › 구성원 › [초대]  seojun@example.com · 편집자 / haneul@example.com · 조회자
POST /api/ledgers/1/members   {"email": "seojun@example.com", "role": "EDITOR"}  → 201 {"user_id": 3, "role": "EDITOR"}
POST /api/ledgers/1/members   {"email": "haneul@example.com", "role": "VIEWER"}  → 201 {"user_id": 4, "role": "VIEWER"}
POST /api/ledgers/1/members   {"email": "nobody@example.com", "role": "VIEWER"}
→ 404  {"error": "USER_NOT_FOUND", "message": "가입되지 않은 이메일입니다 (nobody@example.com)"}

# [화면] 설정 › 계정과목 › [비용 계정 추가] 반려동물 → 그 아래 사료·간식
POST /api/ledgers/1/accounts  {"name": "반려동물", "account_type": "EXPENSE"}                  → 201 {"account_id": …}
POST /api/ledgers/1/accounts  {"name": "사료·간식", "account_type": "EXPENSE", "parent_id": …} → 201
POST /api/ledgers/1/accounts  {"name": "간식", "account_type": "EXPENSE", "parent_id": <사료·간식>}
→ 422  {"error": "VALIDATION_ERROR", "message": "계정과목은 2단계까지만 만들 수 있습니다 (상위 …)"}
```

**결과**

- `app_user` 1행, `ledger` 1행, `ledger_member` 3행
- `account`: 지갑 4개 + 기초 순자산 + 전용 비용 계정 2개
- `journal_entry` 3개(OPENING), `journal_line` 6개. 차변 = 대변 = 8,100,000원
- 실패한 요청(중복 가입, 없는 이메일, 3단계 계정)은 아무 행도 남기지 않는다
- 브라우저에는 세션 쿠키만 남는다. `seed.sql`은 반려동물 계정을 뺀 이 상태에 2025~2026년 전표를 더한 것이다

---

### SC-02. 점심·생필품·수입 기록, 분할 분개, 예산 경고

- **사용자**: 박서준 (EDITOR), 김지민 (OWNER)
- **상황**: 2026-11-08. 서준은 현금으로 점심을 먹고 카드로 에어프라이어를 산다. 지민은 중고 거래 수입을 적고, 이마트에서 장보기와 생필품을 카드 한 번으로 결제한다.
- **목표**: 거래마다 차대가 맞는 전표가 남고, 지갑 잔액이 같은 트랜잭션에서 바뀌며, 이번 전표가 건드린 예산이 알림 비율을 넘으면 경고가 뜬다.

**진행 흐름**

1. 가계부 홈 `/ledgers/1`에서 [+ 지출]을 누르면 전표 입력 창이 열린다.
   - 지갑 선택(현금 지갑 …), 비용 계정 트리 선택(식비 › 외식), 금액, 날짜, 가맹점, 메모, 태그 칩을 입력한다.
   - 분할 결제는 [+ 계정 추가]로 줄을 늘린다.
   - 창이 열릴 때 브라우저가 `crypto.randomUUID()`로 `Idempotency-Key`를 하나 만들어 둔다(SC-10).
2. [저장]을 누르면 `POST /api/ledgers/1/entries`가 호출된다. 서버(FUNC-18)는 다음 순서로 처리한다.
   1. 세션 확인(FUNC-36), 구성원 확인(FUNC-04)
   2. 분개 규칙으로 라인을 만든다 (FUNC-16). 지출은 [차변 비용 계정들, 대변 지갑]이다.
   3. 트랜잭션: `set_config('app.user_id','3')` → `lock_timeout 3s` (FUNC-03)
   4. 계정이 모두 보이는지(RLS) 확인하고 "지갑 → 수익·비용" 순으로 정렬 (FUNC-17, QRY-14)
   5. 헤더 INSERT (QRY-15). RLS가 EDITOR 이상인지, `created_by`가 본인인지 검사한다.
   6. 라인 전체를 **한 문장**으로 INSERT (QRY-16). 행마다 트리거가 실행된다.
      - `fn_line_validate`: 같은 가계부·활성·자본 계정 제한
      - `fn_line_post`: 지갑 잔액 조건부 UPDATE, 비용 라인의 엄격 예산 검사
   7. 태그를 생성·연결하고 (QRY-19~20) 새 잔액을 조회한다 (QRY-17).
   8. COMMIT. 지연 트리거가 라인 2개 이상, **차변 합 = 대변 합**, 유형별 형식을 검사한다.
   9. 커밋 뒤 이번 전표가 건드린 비용 대분류와 월 전체 예산 중 WARN/OVER인 것을 `warnings`로 돌려준다 (QRY-29).
3. 화면은 201 응답을 받아 창을 닫는다. 토스트로 전표 번호·새 잔액·경고를 보여 주고, 홈의 예산 막대와 최근 전표 목록을 다시 불러온다.

**실행 예시**

```http
# [화면] (서준) 홈 › [+ 지출]  지갑 현금 지갑 · 계정 식비›외식 · 9,000 · 2026-11-08 · 김밥천국 · 메모 점심 · #회사 → [저장]
POST /api/ledgers/1/entries
Idempotency-Key: 4f0c…(창을 열 때 생성)
{"kind": "EXPENSE", "entry_date": "2026-11-08", "wallet_id": 101,
 "splits": [{"account_id": 12, "amount": 9000}], "merchant": "김밥천국", "description": "점심", "tags": ["회사"]}
→ 201 Created
{"entry_id": 2681,
 "lines": [{"account_id": 101, "debit": 0, "credit": 9000}, {"account_id": 12, "debit": 9000, "credit": 0}],
 "balances": [{"account_id": 101, "name": "현금 지갑", "balance": 536100}], "warnings": []}
# [화면] 토스트 "전표 #2681 저장 · 현금 지갑 545,100 → 536,100원"

# [화면] (서준) [+ 지출]  신한카드 · 생활·쇼핑›생필품 · 189,000 · 쿠팡 · 에어프라이어 → [저장]
POST /api/ledgers/1/entries
{"kind": "EXPENSE", "entry_date": "2026-11-08", "wallet_id": 103,
 "splits": [{"account_id": 21, "amount": 189000}], "merchant": "쿠팡", "description": "에어프라이어"}
→ 201  {"entry_id": 2682, …, "balances": [{"account_id": 103, "name": "신한카드", "balance": 3724900}],
        "warnings": ["생활·쇼핑 500,200 / 600,000원 (83.4%)"]}
# [화면] 노란 토스트 "⚠ 생활·쇼핑 예산 83.4% 사용 (알림 기준 80%)" · 홈 예산 막대가 노란색으로

# [화면] (지민) [+ 수입]  국민 생활비통장 · 부수입 · 45,000 · 당근마켓 · 유아 의자 판매 → [저장]
POST /api/ledgers/1/entries
{"kind": "INCOME", "entry_date": "2026-11-08", "wallet_id": 102,
 "splits": [{"account_id": 10, "amount": 45000}], "merchant": "당근마켓", "description": "유아 의자 판매"}
→ 201  {"entry_id": 2683, "lines": [{"account_id": 102, "debit": 45000, "credit": 0},
                                     {"account_id": 10, "debit": 0, "credit": 45000}],
        "balances": [{"account_id": 102, "name": "국민 생활비통장", "balance": 29405920}], "warnings": []}

# [화면] (지민) [+ 지출]  신한카드 · 식비›장보기 32,000 · [+ 계정 추가] 생활·쇼핑›생필품 18,000 · 이마트 → [저장]
POST /api/ledgers/1/entries
{"kind": "EXPENSE", "entry_date": "2026-11-08", "wallet_id": 103,
 "splits": [{"account_id": 13, "amount": 32000}, {"account_id": 21, "amount": 18000}],
 "merchant": "이마트", "description": "주말 장보기"}
→ 201
{"entry_id": 2684,
 "lines": [{"account_id": 103, "debit": 0, "credit": 50000},
           {"account_id": 13, "debit": 32000, "credit": 0},
           {"account_id": 21, "debit": 18000, "credit": 0}],
 "balances": [{"account_id": 103, "name": "신한카드", "balance": 3774900}],
 "warnings": ["생활·쇼핑 518,200 / 600,000원 (86.4%)"]}

# [화면] 예산 탭 /ledgers/1/budgets/2026-11
GET /api/ledgers/1/budgets/2026-11-01
→ 200
[{"budget_id": 133, "account": "월 전체",  "budget": 5500000, "spent": 1892200, "remaining": 3607800, "used_pct": 34.4, "is_strict": false, "status": "OK"},
 {"budget_id": 134, "account": "식비",     "budget": 1800000, "spent": 286000,  "remaining": 1514000, "used_pct": 15.9, "is_strict": false, "status": "OK"},
 {"budget_id": 135, "account": "주거·통신", "budget": 1000000, "spent": 650000,  "remaining": 350000,  "used_pct": 65.0, "is_strict": false, "status": "OK"},
 {"budget_id": 136, "account": "교통",     "budget": 350000,  "spent": 27300,   "remaining": 322700,  "used_pct": 7.8,  "is_strict": false, "status": "OK"},
 {"budget_id": 137, "account": "생활·쇼핑", "budget": 600000,  "spent": 518200,  "remaining": 81800,   "used_pct": 86.4, "is_strict": false, "status": "WARN"},
 {"budget_id": 138, "account": "문화·여가", "budget": 1400000, "spent": 253000,  "remaining": 1147000, "used_pct": 18.1, "is_strict": true,  "status": "OK"}]
# [화면] 6개 예산 막대(WARN은 노랑, 엄격 예산은 🔒 표시)
```

**결과**

- `journal_entry` 4개(#2681~2684), `journal_line` 9개, `entry_tag` 1행이 추가된다. 전표마다 차변 = 대변이다.
- 지갑 잔액: 현금 −9,000, 카드 +239,000, 통장 +45,000. 모두 트리거가 바꿨다.
- `budget`은 바뀌지 않는다. 사용액은 매번 비용 계정의 (차변 − 대변)으로 계산한다.

---

### SC-03. 카드 대금을 통장에서 이체

- **사용자**: 김지민 (OWNER)
- **상황**: 11월 14일 결제일. 10월 신한카드 사용액을 생활비 통장에서 갚는다.
- **목표**: 이체가 두 지갑의 잔액만 바꾸고, 지출로 이중 계산되지 않는다.

**진행 흐름**

1. 거래 화면 `/ledgers/1/entries`에서 기간 10월, 계정 신한카드, 유형 지출로 거른다. 표 아래 합계 줄에서 사용액을 확인한다 (FUNC-23, QRY-25~26).
2. 홈에서 [이체]를 누른다. 출금 지갑 국민 생활비통장, 입금 지갑 신한카드, 금액을 넣고 저장한다 (FUNC-18).
   - 라인은 [차변 신한카드, 대변 국민 생활비통장]이다. 둘 다 지갑이라 account_id 순(102 → 103)으로 INSERT된다.
   - 통장은 자산 대변이라 감소하고, 0 미만이면 거부된다. 카드는 부채 차변이라 갚을 돈이 감소한다.
3. COMMIT 시 지연 트리거가 "이체 전표는 지갑 라인만"인지 검사한다.
4. 화면이 지갑 목록 카드(FUNC-11, QRY-11)를 다시 그린다. 카드의 이번 달 증가는 사용액, 감소는 납부액이다. 순자산은 자산 − 부채다.

**실행 예시**

```http
# [화면] 거래 › 필터 [2026-10-01 ~ 2026-10-31] [계정: 신한카드] [유형: 지출] → [검색]
GET /api/ledgers/1/entries?from=2026-10-01&to=2026-10-31&account=103&kind=EXPENSE&size=20
→ 200  {"items": [{"entry_id": 2646, "entry_date": "2026-10-31", "kind": "EXPENSE", "amount": 4700,
                   "debit_accounts": "카페·간식", "credit_accounts": "신한카드", "merchant": "CU", …}, …],
        "total_count": 62, "total_amount": 2712100, "page": 1, "pages": 4}
# [화면] 표 아래 "62건 · 합계 2,712,100원"

# [화면] 홈 › [이체]  출금 국민 생활비통장 → 입금 신한카드 · 2,712,100 · 2026-11-14 · 10월 카드대금 → [저장]
POST /api/ledgers/1/entries
{"kind": "TRANSFER", "entry_date": "2026-11-14", "wallet_id": 102, "to_wallet_id": 103,
 "amount": 2712100, "description": "10월 카드대금"}
→ 201
{"entry_id": 2685,
 "lines": [{"account_id": 102, "debit": 0, "credit": 2712100}, {"account_id": 103, "debit": 2712100, "credit": 0}],
 "balances": [{"account_id": 102, "name": "국민 생활비통장", "balance": 26693820},
              {"account_id": 103, "name": "신한카드", "balance": 1062800}], "warnings": []}

# [화면] 홈 지갑 카드 갱신
GET /api/ledgers/1/wallets?month=2026-11-01
→ 200
{"wallets": [
  {"account_id": 101, "name": "현금 지갑",       "account_type": "ASSET",     "balance": 536100,   "month_increase": 100000,  "month_decrease": 38700},
  {"account_id": 102, "name": "국민 생활비통장", "account_type": "ASSET",     "balance": 26693820, "month_increase": 45000,   "month_decrease": 3602800},
  {"account_id": 103, "name": "신한카드",        "account_type": "LIABILITY", "balance": 1062800,  "month_increase": 1062800, "month_decrease": 2712100},
  {"account_id": 104, "name": "비상금 적금",     "account_type": "ASSET",     "balance": 38290452, "month_increase": 0,       "month_decrease": 0}],
 "net_worth": 64457572}
# [화면] "순자산(자산 − 부채) 64,457,572원" — 이체 전과 같음
```

**결과**

- `journal_entry` 1개(TRANSFER)와 `journal_line` 2개가 추가된다. 통장 −2,712,100, 카드(부채) −2,712,100이다.
- 순자산과 손익(QRY-30), 예산 사용액(QRY-29)은 바뀌지 않는다. 수익·비용 계정 라인이 없기 때문이다.

---

### SC-04. 다음 달 예산 복사·조정

- **사용자**: 김지민 (OWNER). 박서준(EDITOR)이 예산을 바꾸려다 거부된다.
- **상황**: 11월 말, 12월 예산을 세운다. 연말 모임 때문에 식비를 늘리고 경조사 예산을 새로 만든다.
- **목표**: 한 번에 복사한 뒤 필요한 것만 고친다. 같은 달·같은 계정 예산은 하나만 존재한다.

**진행 흐름**

1. 예산 화면 `/ledgers/1/budgets/2026-12`의 빈 표에서 [지난달에서 복사]를 누른다 (FUNC-25, QRY-28 `INSERT … SELECT … ON CONFLICT DO NOTHING`). 두 번 눌러도 안전하다.
2. 식비 행의 금액을 고쳐 저장하고, [예산 추가]로 경조사·선물을 넣는다 (FUNC-24, QRY-27 upsert).
   - API는 `PUT`이다. 새로 만들었으면 201, 수정했으면 200을 돌려준다(`xmax = 0`).
3. 계정 선택 상자에는 비용 대분류만 나온다. 그래도 API로 소분류를 보내면 트리거 `trg_budget_guard`가 거부해 422가 된다.
4. 서준의 화면에는 예산 편집 버튼이 보이지 않는다. API를 직접 호출해도 RLS 정책(OWNER만)이 거부해 403이 된다.

**실행 예시**

```http
# [화면] 예산 › 2026-12 › [지난달에서 복사]
POST /api/ledgers/1/budgets/2026-12-01/copy-from/2026-11-01   → 200 {"copied": 6}
POST /api/ledgers/1/budgets/2026-12-01/copy-from/2026-11-01   → 200 {"copied": 0}
# [화면] 두 번째 클릭은 "이미 모두 복사되어 있습니다"

# [화면] 식비 행 금액 1,800,000 → 2,000,000 [저장] / [예산 추가] 경조사·선물 300,000 · 알림 90%
PUT /api/ledgers/1/budgets/2026-12-01  {"account_id": 1, "amount": 2000000}                    → 200 {"budget_id": 140, "inserted": false}
PUT /api/ledgers/1/budgets/2026-12-01  {"account_id": 8, "amount": 300000, "alert_ratio": 0.9} → 201 {"budget_id": 152, "inserted": true}

# (API로 소분류 외식(12)에 예산을 보내면)
PUT /api/ledgers/1/budgets/2026-12-01  {"account_id": 12, "amount": 400000}
→ 422  {"error": "VALIDATION_ERROR", "message": "예산은 비용 대분류에만 설정할 수 있습니다"}

# (서준 세션으로 직접 호출하면)
PUT /api/ledgers/1/budgets/2026-12-01  {"account_id": 3, "amount": 400000}
→ 403  {"error": "FORBIDDEN", "message": "권한이 없습니다",
        "detail": {"db": "new row violates row-level security policy for table \"budget\""}}
```

**결과**

- `budget`에 2026-12-01 행 7개(복사 6 + 신규 1)가 생기고, 식비는 2,000,000원이 된다.
- 거부된 요청 2건은 아무 행도 남기지 않는다.
- 월 전체 예산(account_id NULL)도 `UNIQUE NULLS NOT DISTINCT` 때문에 한 달에 하나뿐이다.

---

### SC-05. 거래 검색과 월간 손익·재무상태 보고서

- **사용자**: 김하늘 (VIEWER)
- **상황**: 하늘이 올해 스타벅스 결제 내역과 10월 보고서를 본다.
- **목표**: 복합 조건으로 검색하고, 한 화면의 보고서들이 같은 시점의 데이터인지 확인한다. 조회자에게는 쓰기 버튼이 보이지 않고, 직접 호출해도 거부된다.

**진행 흐름**

1. 거래 화면의 필터 바에서 조건을 고른다. 브라우저 주소에도 쿼리 문자열이 남아 새로 고침·공유가 된다.
   - 기간, 유형, 계정(트리), 최소·최대 금액, 키워드, 태그, 정렬(날짜·금액 ↑↓), 페이지 크기
2. 서버(FUNC-23)의 처리 방식은 다음과 같다.
   - `sort`는 `Literal` 4종, `size`는 1~100만 받는다. 그 밖의 값은 FastAPI가 422로 막는다.
   - 키워드의 `%`, `_`는 이스케이프한다.
   - 목록(QRY-25)과 건수·합계(QRY-26)를 REPEATABLE READ READ ONLY 한 스냅샷에서 실행한다.
   - 취소된 전표와 역분개는 숨긴다. 금액은 차변 합계이고, 차변·대변 계정 이름을 함께 준다.
3. 대분류 "식비"를 고르면 소분류(외식·장보기·카페) 라인이 있는 전표가 모두 나온다.
4. 보고서 화면 `/ledgers/1/report?month=2026-10`은 `GET /api/ledgers/1/report` 한 번으로 다섯 표를 받는다 (FUNC-34). 서버는 REPEATABLE READ READ ONLY, `statement_timeout 5s` 트랜잭션 하나에서 다음을 실행한다.
   - 손익 추이 (QRY-30)
   - 비용 비중·전월 대비 (QRY-31)
   - 구성원별 (QRY-32), 태그별 (QRY-33)
   - 재무상태 (QRY-34)

   화면은 Chart.js로 손익 꺾은선, 비용 도넛, 구성원 막대를 그리고 재무상태는 표로 보여 준다.
5. 하늘의 화면에는 [+ 지출] 버튼이 없다(구성원 역할에 따라 템플릿이 숨김). API를 직접 호출해도 RLS가 거부해 403이 된다.

**실행 예시**

```http
# [화면] 거래 › 키워드 "스타벅스" · 2026-01-01~2026-11-30 · 정렬 금액↓ · 5개씩
GET /api/ledgers/1/entries?from=2026-01-01&to=2026-11-30&q=스타벅스&sort=amount_desc&size=5
→ 200
{"items": [
  {"entry_id": 1541, "entry_date": "2026-02-12", "kind": "EXPENSE", "amount": 11600, "debit_accounts": "카페·간식", "credit_accounts": "현금 지갑", "merchant": "스타벅스", "description": null, "created_by": "김지민"},
  {"entry_id": 1842, "entry_date": "2026-04-27", "kind": "EXPENSE", "amount": 11400, "debit_accounts": "카페·간식", "credit_accounts": "신한카드", "merchant": "스타벅스", "description": null, "created_by": "박서준"},
  {"entry_id": 2166, "entry_date": "2026-07-26", "amount": 11300, "credit_accounts": "신한카드", "description": "장보기 주간분", "created_by": "김지민", …},
  {"entry_id": 2311, "entry_date": "2026-08-21", "amount": 11100, "credit_accounts": "현금 지갑", "created_by": "박서준", …},
  {"entry_id": 2103, "entry_date": "2026-07-07", "amount": 11100, "credit_accounts": "신한카드", "created_by": "김지민", …}],
 "total_count": 35, "total_amount": 265600, "page": 1, "pages": 7}
# [화면] 표 5행 + "35건 · 265,600원 · 1/7 페이지"

# [화면] 계정 필터 "식비"(대분류) · 최소 10,000원
GET /api/ledgers/1/entries?from=2026-01-01&to=2026-11-30&account=1&min=10000&size=20
→ 200  {"items": [{"entry_id": 2684, "amount": 50000, "debit_accounts": "장보기 / 생필품", "credit_accounts": "신한카드", "merchant": "이마트", …}, …],
        "total_count": 432, "total_amount": 16767600, "page": 1, "pages": 22}

# [화면] 보고서 › 2026-10
GET /api/ledgers/1/report?month=2026-10-01
→ 200
{"pnl_trend": [
   {"month": "2026-05", "revenue": 7012045, "expense": 4583690, "net_income": 2428355, "saving_rate_pct": 34.6, "total_budget": 5500000},
   {"month": "2026-06", "revenue": 7012787, "expense": 5146020, "net_income": 1866767, "saving_rate_pct": 26.6, …},
   {"month": "2026-07", "revenue": 7012146, "expense": 4874810, "net_income": 2137336, "saving_rate_pct": 30.5, …},
   {"month": "2026-08", "revenue": 7014553, "expense": 3957810, "net_income": 3056743, "saving_rate_pct": 43.6, …},
   {"month": "2026-09", "revenue": 8512336, "expense": 4147660, "net_income": 4364676, "saving_rate_pct": 51.3, …},
   {"month": "2026-10", "revenue": 7014762, "expense": 4742720, "net_income": 2272042, "saving_rate_pct": 32.4, …}],
 "expense_breakdown": [
   {"rank": 1, "account": "식비",      "entries": 59, "amount": 1748200, "share_pct": 36.9, "prev_amount": 1432700, "diff": 315500},
   {"rank": 2, "account": "주거·통신", "entries": 3,  "amount": 950720,  "share_pct": 20.0, "prev_amount": 948660,  "diff": 2060},
   {"rank": 3, "account": "문화·여가", "entries": 4,  "amount": 688900,  "share_pct": 14.5, "prev_amount": 255700,  "diff": 433200},
   … (생활·쇼핑 413,200 / 교육 356,300 / 경조사·선물 289,100 / 교통 211,400 / 건강·의료 84,900)],
 "members": [{"name": "김지민", "role": "OWNER",  "entries": 62, "total": 3264720, "max_amount": 650000},
             {"name": "박서준", "role": "EDITOR", "entries": 47, "total": 1478000, "max_amount": 204900},
             {"name": "김하늘", "role": "VIEWER", "entries": 0,  "total": 0,       "max_amount": null}],
 "tags": [{"tag": "여행", "entries": 27, "total": 6322900, …}, {"tag": "회사", "entries": 69, "total": 2075000, …},
          {"tag": "경조사", "entries": 18, "total": 1778800, …}, {"tag": "명절", "entries": 12, "total": 611460, …},
          {"tag": "데이트", "entries": 29, "total": 490100, …}],
 "balance_sheet": {"as_of": "2026-10-31", "rows": [
   {"label": "현금 지갑", "amount": 474800}, {"label": "국민 생활비통장", "amount": 30251620},
   {"label": "비상금 적금", "amount": 38290452}, {"label": "ASSET 합계", "amount": 69016872},
   {"label": "신한카드", "amount": 2712100}, {"label": "LIABILITY 합계", "amount": 2712100},
   {"label": "순자산 (자산 − 부채)", "amount": 66304772}]}}

# (하늘이 개발자 도구로 지출을 직접 보내면)
POST /api/ledgers/1/entries  {"kind": "EXPENSE", "wallet_id": 101, "splits": [{"account_id": 12, "amount": 5000}], …}
→ 403  {"error": "FORBIDDEN", "message": "권한이 없습니다",
        "detail": {"db": "new row violates row-level security policy for table \"journal_entry\""}}
```

**결과**

조회만 하므로 DB 상태는 바뀌지 않는다. 마지막 403 요청도 헤더 INSERT 단계에서 거부되어 남는 행이 없다. 다만 IDENTITY 번호(#2686)는 하나 쓰인다. 검산(TEST-27) 결과는 다음과 같다.

- 비용 대분류 합 4,742,720원 = 10월 비용 = 구성원별 합(3,264,720 + 1,478,000)
- 이체는 어디에도 포함되지 않는다
- 오늘 기준 재무상태 순자산은 지갑 카드의 순자산과 같다

---

### SC-06. 월급·통신비 자동 등록 (실행기 중복 실행)

- **사용자**: 정기 거래 실행기(cron이 매일 00:10에 배치 스크립트 실행), 운영자(관리자 화면의 [지금 실행])
- **상황**: 11-15 통신비(카드 자동결제), 11-25 두 사람의 월급. 서버 점검 후 운영자가 관리자 화면에서 [지금 실행]을 누르는 순간 cron 실행과 겹쳐 **실행기 두 개가 동시에** 돈다.
- **목표**: 규칙·날짜마다 전표가 정확히 한 번 생긴다. 일반 사용자는 실행할 수 없다.

**진행 흐름** (FUNC-32)

1. 실행 경로는 두 가지이고, 둘 다 같은 함수 `run_recurring_rules(run_date)`를 `moa_batch` 계정으로 호출한다.
   - **cron**: `python -m src.jobs.recurring`. 웹 서버와 별개의 배치 프로세스다.
   - **관리자 화면** `/admin`의 [정기 거래 지금 실행]: `POST /api/admin/recurring/run?date=…`. 먼저 `is_admin()`을 확인하고, 일반 사용자는 403이다.
2. 날짜가 된 활성 규칙 id를 가져온다 (QRY-36, 부분 인덱스 `idx_rr_due`).
3. 규칙마다 **별도 트랜잭션**을 연다.
   1. `FOR UPDATE SKIP LOCKED`로 규칙을 잠근다 (QRY-37). 다른 실행기가 잡은 규칙은 건너뛴다.
   2. 전표 헤더를 `ON CONFLICT ON CONSTRAINT uq_entry_recurring DO NOTHING`으로 INSERT한다 (QRY-38). 0행이면 라인을 만들지 않는다.
   3. 라인을 INSERT한다 (QRY-16). `recurring_id`가 있으면 엄격 예산 검사를 건너뛴다.
   4. 다음 실행일을 옮기고 (QRY-39) COMMIT한다.
4. 밀린 달이 있으면 반복한다. 잔액 부족이면 그 규칙만 롤백해 `failed`로 세고, 다음 실행 때 다시 시도한다.

**실행 예시**

```http
# [화면] (운영자) /admin › 정기 거래 › 기준일 2026-11-15 › [지금 실행]
POST /api/admin/recurring/run?date=2026-11-15
→ 200  {"run_date": "2026-11-15", "created": 1, "skipped": 0, "failed": 0,
        "entries": [{"rule": 4, "description": "휴대폰 2회선", "entry_id": 2687, "date": "2026-11-15"}]}

# 11-25 00:10  cron 배치와 운영자의 [지금 실행]이 동시에
[cron ] $ python -m src.jobs.recurring --date 2026-11-25
[cron ] 2026-11-25 정기 거래: 생성 2 · 건너뜀 0 · 실패 0  (#2688 지민 월급, #2689 서준 월급)
[admin] POST /api/admin/recurring/run?date=2026-11-25
        → 200 {"run_date": "2026-11-25", "created": 0, "skipped": 0, "failed": 0, "entries": []}

# [화면] [지금 실행] 한 번 더
POST /api/admin/recurring/run?date=2026-11-25   → 200 {"created": 0, …}

# (지민이 같은 API를 호출하면)
POST /api/admin/recurring/run?date=2026-11-25
→ 403  {"error": "FORBIDDEN", "message": "관리자만 사용할 수 있습니다"}
```

※ 두 실행기가 규칙을 나누는 방식은 타이밍에 따라 다릅니다. 한쪽이 2건을 다 만들 수도, 1건씩 나눌 수도 있습니다. 어느 경우든 **합계는 3건**입니다. 뒤늦게 시작한 쪽은 대상 목록이 비어 `skipped`도 0일 수 있습니다.

**결과**

- `recurring_id`가 있는 전표 3개(#2687~2689)가 추가된다.
- 신한카드 1,062,800 → 1,151,800, 통장 26,693,820 → 33,693,820.
- 규칙 1·2·4의 `next_run_date`가 12월로 옮겨진다. 중복 전표는 없다.

---

### SC-07. 현금 지갑 마지막 1만 원을 두 사람이 동시에 사용 (예외: 동시 갱신)

- **사용자**: 김지민, 박서준 (각자 자기 휴대폰 브라우저)
- **상황**: 지민이 남은 현금 526,100원을 통장에 넣어(이체 #2690) 현금 지갑 잔액은 10,000원이다. 두 사람의 홈 화면에는 모두 "현금 지갑 10,000원"이 떠 있다. 같은 순간 지민은 김밥천국 7,000원, 서준은 메가커피 7,000원을 현금 지출로 저장한다.
- **기대 동작**: 1건만 201이고, 다른 1건은 409 `INSUFFICIENT_BALANCE`다. 실패한 쪽은 **전표 헤더까지 전부 롤백**된다. 잔액은 3,000원이고 전표는 1개만 남는다.

**진행 흐름**

1. 두 요청이 거의 동시에 서버에 도착한다. uvicorn은 각 요청을 별도 스레드에서 처리하고, 요청마다 DB 연결이 따로 열린다. 각자 전표 헤더까지 INSERT한다. 헤더끼리는 서로 막지 않는다.
2. 두 트랜잭션의 라인 INSERT에서 트리거 `fn_line_post`가 같은 행에 조건부 UPDATE를 보낸다.

   ```sql
   UPDATE account SET balance = balance + (0 - 7000)
    WHERE account_id = 101 AND (wallet_type = 'CARD' OR balance + (0 - 7000) >= 0)
   ```

3. 먼저 온 쪽이 행 잠금을 얻어 10,000 → 3,000으로 바꾼다. 다른 쪽은 잠금을 기다린다.
4. 먼저 온 쪽이 COMMIT하면 대기하던 쪽이 깨어난다. READ COMMITTED에서 PostgreSQL은 **최신 행(3,000원)으로 WHERE를 다시 평가**한다. 결과는 0행 갱신이다.
5. 트리거가 SQLSTATE 23514(제약 `ck_account_balance`)를 던진다. FUNC-37이 이를 409로 바꾸고, 트랜잭션 전체가 ROLLBACK된다.
6. 실패한 쪽 화면은 입력 창을 그대로 둔 채 빨간 안내를 띄우고, 지갑 잔액을 다시 불러와 3,000원으로 고친다. 화면에 보이던 잔액이 오래된 값이어도 DB가 판정하므로 문제가 없다.

※ "SELECT로 잔액을 읽고 → 파이썬에서 비교하고 → UPDATE"하면 두 요청이 모두 10,000원을 읽는 갱신 분실이 생깁니다. 조건부 UPDATE는 읽기·비교·쓰기를 한 문장에서 행 잠금과 함께 처리합니다.

**실행 예시** (`tests/run_concurrent.py cash`: 두 사용자 세션으로 로그인한 httpx 클라이언트가 `threading.Barrier` 뒤 동시에 요청)

```http
# [화면] (지민) [+ 지출] 현금 지갑 · 식비›외식 · 7,000 · 김밥천국 → [저장]
# [화면] (서준) [+ 지출] 현금 지갑 · 식비›카페·간식 · 7,000 · 메가커피 → [저장]   ← 같은 순간
[서준] POST /api/ledgers/1/entries {"kind": "EXPENSE", "wallet_id": 101, "splits": [{"account_id": 14, "amount": 7000}], "merchant": "메가커피", …}
       → 201 {"entry_id": 2691, "balances": [{"account_id": 101, "name": "현금 지갑", "balance": 3000}], …}
[지민] POST /api/ledgers/1/entries {"kind": "EXPENSE", "wallet_id": 101, "splits": [{"account_id": 12, "amount": 7000}], "merchant": "김밥천국", …}
       → 409 {"error": "INSUFFICIENT_BALANCE", "message": "현금 지갑 잔액이 부족합니다 (현재 3000원, 필요 7000원)"}
# [화면] (서준) 토스트 "전표 #2691 저장 · 현금 지갑 3,000원"
# [화면] (지민) 입력 창 위 빨간 안내 "현금 지갑 잔액이 부족합니다 (현재 3000원, 필요 7000원)" · 지갑 잔액 표시 3,000원으로 갱신
```

※ 어느 쪽이 성공할지는 도착 순서에 따라 다릅니다. 항상 정확히 1건만 성공합니다.

**결과**

- 현금 지갑 balance = 3,000원(≥ 0). 성공한 전표 1개와 라인 2개만 남는다.
- 실패한 요청의 헤더(#2692)는 롤백되어 번호만 비어 있다.
- 잔액 대조(QRY-40)는 0행이다. (TEST-06)

---

### SC-08. 엄격 예산 잔여분에 동시 지출 (예외: 동시 갱신)

- **사용자**: 김지민, 박서준
- **상황**: 11월 문화·여가 예산은 1,400,000원 **엄격 예산**이다. 11-06 제주 숙소 1,127,000원(#2693)으로 사용액이 1,380,000원이고, 잔여는 20,000원이다. 지민은 디즈니+ 15,000원(카드), 서준은 영화표 15,000원(통장)을 거의 동시에 저장한다. **결제 지갑이 서로 달라서** 잔액 잠금으로는 서로를 막지 못한다.
- **기대 동작**: 1건만 201이다(사용액 1,395,000원). 다른 1건은 409 `BUDGET_EXCEEDED`이고 롤백된다.

**진행 흐름**

1. 지민 쪽 요청의 비용 라인 INSERT 트리거가 해당 월의 엄격 예산 행(문화·여가, budget_id 138)을 `SELECT … FOR UPDATE`로 잠근다.
2. 잠금을 가진 채 그 달 문화·여가 비용을 합산한다. 1,395,000 ≤ 1,400,000이므로 통과한다.
3. 서준 쪽 트리거도 같은 예산 행을 `FOR UPDATE`로 요청하고 지민의 COMMIT까지 **기다린다**.
4. 지민이 COMMIT하면 서준이 잠금을 얻는다. 다음 합계 문장은 READ COMMITTED의 **새 스냅샷**으로 두 지출을 모두 본다. 1,410,000 > 1,400,000이므로 오류(제약 이름 `strict_budget`)가 나고, 409로 응답한다.
5. 트리거의 **격리 수준 가드**: 지출 기록이 READ COMMITTED가 아니면 거부한다. REPEATABLE READ에서는 B의 스냅샷이 잠금 대기 전에 고정돼 둘 다 통과하는 문제를 설계 단계 실험에서 확인했다. 앱 설정 실수로 격리 수준이 바뀌어도 초과는 생기지 않는다(TEST-08).
6. 실패한 쪽 화면은 예산 막대를 다시 불러와 "문화·여가 잔여 5,000원"을 보여 준다.

※ 예산 사용액은 여러 라인의 합계라서 조건부 UPDATE 하나로 막을 수 없습니다. 그래서 "합계 → 판단 → 저장" 구간을 예산 행 하나로 직렬화합니다. 트리거는 SECURITY DEFINER여서 EDITOR가 예산 UPDATE 권한이 없어도 잠글 수 있습니다.

**실행 예시** (`tests/run_concurrent.py strict`. 경합 순서를 고정하려고 지민 요청에 `X-Moa-Pause: before_commit:1.0`(테스트 모드 전용 헤더)을 붙임)

```http
# [화면] 예산 › 문화·여가 1,380,000 / 1,400,000 (98.6%) 🔒 WARN
[지민] POST /api/ledgers/1/entries {"wallet_id": 103, "splits": [{"account_id": 23, "amount": 15000}], "merchant": "디즈니+", …}
       → 201 {"entry_id": 2694, "balances": [{"account_id": 103, "name": "신한카드", "balance": 2293800}],
              "warnings": ["문화·여가 1,395,000 / 1,400,000원 (99.6%)"]}
[서준] POST /api/ledgers/1/entries {"wallet_id": 102, "splits": [{"account_id": 24, "amount": 15000}], "merchant": "CGV", …}
       → 409 {"error": "BUDGET_EXCEEDED", "message": "엄격 예산 초과: 문화·여가 (사용 1410000원 > 한도 1400000원)"}
# [화면] (서준) "🔒 문화·여가는 엄격 예산입니다. 남은 금액 5,000원" 안내

GET /api/ledgers/1/budgets/2026-11-01
→ 200 [… {"budget_id": 138, "account": "문화·여가", "budget": 1400000, "spent": 1395000, "remaining": 5000,
          "used_pct": 99.6, "is_strict": true, "status": "WARN"}]
```

**결과**

- 문화·여가 사용액 1,395,000원(한도 이하).
- 지민의 전표만 남고 카드 +15,000이다. 서준의 통장 잔액은 바뀌지 않는다.
- `budget` 행은 잠기기만 했고 값은 그대로다. (TEST-07, TEST-08)

---

### SC-09. 저장 도중 오류·차대 불일치·서버 강제 종료·DB 연결 끊김 (예외: 트랜잭션 중단)

- **사용자**: 박서준
- **상황**: 다섯 가지 중단 상황. (b)~(e)의 장애는 `MOA_TEST_MODE=1`로 띄운 서버에서만 동작하는 테스트 헤더로 흉내 낸다.
  - (a) 다이소 32,000원(통장) 지출에 태그 `#집꾸미기`, `#이사 준비`를 붙였다. 둘째 태그의 공백 때문에 `ck_tag_name` 위반이다. 헤더·라인·잔액 반영이 **끝난 뒤** 마지막 단계에서 실패한다.
  - (b) 서버 코드 버그로 차변 8,000 / 대변 9,000인 전표가 만들어진다(`X-Moa-Fault: unbalanced`).
  - (c) 라인 INSERT 직후 서버 예외(`X-Moa-Fault: after_lines`).
  - (d) 라인 INSERT 뒤 처리 중(`X-Moa-Pause: after_lines:30`)에 **서버 프로세스 강제 종료**(`kill -9` uvicorn, 정전·OOM 흉내).
  - (e) 같은 대기 중에 **DB 연결이 끊김**(관리자가 `pg_terminate_backend`, 네트워크 단절 흉내).
- **기대 동작**: 다섯 경우 모두 헤더·라인·잔액·태그가 **전부 롤백**된다. 화면에는 저장되지 않았다는 안내가 나온다.

**진행 흐름**

1. (a) 태그 INSERT(QRY-19)에서 23514가 난다. FUNC-03의 트랜잭션 블록이 ROLLBACK을 보내고, 422 `INVALID_TAG`로 응답한다. 앞에서 만든 태그 "집꾸미기", 헤더, 라인, 트리거가 바꾼 잔액까지 함께 사라진다.
2. (b) 라인까지 성공하고 카드 잔액도 트리거가 바꿔 둔다. **COMMIT 순간** 지연 트리거가 불일치를 발견해 COMMIT이 실패하고, 트랜잭션 전체가 롤백된다. 응답은 422 `UNBALANCED_ENTRY`다. 서버 버그도 원장을 깨뜨리지 못한다.
3. (c) 서버 예외 → 같은 경로로 ROLLBACK, 500 응답.
4. (d) 처리 중에 다른 터미널(관리자 계정, `pg_monitor` 권한)에서 보면 `moa_app` 세션이 `idle in transaction`이다. 다른 세션에서 본 카드 잔액은 그대로다.
   - uvicorn을 `kill -9`로 죽이면 ROLLBACK을 보낼 기회도 없이 TCP 연결이 끊긴다. PostgreSQL 서버가 이를 감지하고 미완료 트랜잭션을 abort한다.
   - 브라우저는 응답을 못 받으므로 "서버와 연결이 끊겼습니다. 저장되지 않았을 수 있으니 거래 목록을 확인하세요"를 띄운다. 다시 저장해도 같은 `Idempotency-Key`를 쓰므로, 혹시 저장됐더라도 중복되지 않는다.
5. (e) DB 쪽에서 연결이 끊기면 트랜잭션은 서버(DB)에서 abort된다. 앱은 `OperationalError`를 받아 503 `DB_UNAVAILABLE`(`Retry-After: 1`)로 응답한다.

※ 사용자가 저장 중에 **브라우저 탭을 닫거나 새로 고침해도** 서버는 그 요청을 끝까지 처리합니다(커밋되거나, 오류면 롤백). 반쯤 저장되는 일은 없고, 다시 열었을 때 목록에서 결과를 확인할 수 있습니다. 같은 이유로 uvicorn을 Ctrl+C로 정상 종료하면 처리 중인 요청이 끝난 뒤 종료됩니다. 그래서 "중단"은 서버 강제 종료와 DB 연결 끊김으로 재현합니다.

**실행 예시**

```http
# (a) [화면] [+ 지출] 국민 생활비통장 · 생활·쇼핑›생필품 · 32,000 · 다이소 · 태그 [집꾸미기] [이사 준비] → [저장]
POST /api/ledgers/1/entries {"wallet_id": 102, "splits": [{"account_id": 21, "amount": 32000}], "merchant": "다이소", "tags": ["집꾸미기", "이사 준비"], …}
→ 422 {"error": "INVALID_TAG", "message": "태그 이름에는 공백, #, 쉼표를 쓸 수 없습니다",
       "detail": {"db": "new row for relation \"tag\" violates check constraint \"ck_tag_name\""}}
# [화면] 태그 칩 "이사 준비"에 빨간 테두리 · 통장 34,219,920원 그대로 · 전표 수 그대로 · '집꾸미기' 태그도 없음

# (b) 테스트 모드: 서버가 대변을 1,000원 적게 만드는 버그
POST /api/ledgers/1/entries   X-Moa-Fault: unbalanced   {"wallet_id": 103, "splits": [{"account_id": 12, "amount": 9000}], …}
→ 422 {"error": "UNBALANCED_ENTRY", "message": "전표 2697의 차변 합계(8000)와 대변 합계(9000)가 다릅니다"}
# → 신한카드 잔액 그대로 (라인 INSERT 때 트리거가 바꾼 잔액도 롤백)

# (c)
POST /api/ledgers/1/entries   X-Moa-Fault: after_lines   {…, "amount": 30000}
→ 500 {"error": "FAULT_INJECTED", "message": "테스트용 장애 주입 (after_lines)"}

# (d) 처리 중 서버 강제 종료
POST /api/ledgers/1/entries   X-Moa-Pause: after_lines:30   {"wallet_id": 103, "splits": [{"account_id": 12, "amount": 55000}], "merchant": "명륜진사갈비"}
[터미널] $ psql -d moa -c "SELECT usename, state FROM pg_stat_activity WHERE usename = 'moa_app';"
          moa_app | idle in transaction            ← 라인까지 넣고 대기 중, 카드 잔액은 다른 세션에서 그대로
[터미널] $ kill -9 <uvicorn pid>
(브라우저) 응답 없음 → [화면] "서버와 연결이 끊겼습니다. 거래 목록에서 저장 여부를 확인하세요"
[터미널] $ psql … → moa_app 세션 0개 · 신한카드 잔액·전표 수 변화 없음

# (e) 처리 중 DB 연결 끊김 (서버 재시작 후)
POST /api/ledgers/1/entries   X-Moa-Pause: after_lines:30   {…, "amount": 55000}
[터미널] $ psql -d moa -c "SELECT pg_terminate_backend(<moa_app pid>);"
→ 503  Retry-After: 1
{"error": "DB_UNAVAILABLE", "message": "DB 연결이 끊겨 저장하지 않았습니다. 잠시 후 다시 시도하세요"}
# → 잔액·전표 수 변화 없음
```

**결과**

- 다섯 경우 모두 `journal_entry`·`journal_line`·`tag`·`entry_tag` 행 수와 `account.balance`가 요청 전과 같다.
- 불균형 탐지(QRY-41)와 잔액 대조(QRY-40)는 0행이다. (TEST-09 ~ TEST-11)

---

### SC-10. 같은 전표 동시 수정, 저장 버튼 연타, 취소 (예외: 동시 갱신·중복 요청)

- **사용자**: 김지민, 박서준
- **상황**: 세 가지 상황.
  - (a) 교촌치킨 48,000원(카드, #2701)의 상세 화면을 두 사람이 각자 열었다. 지민은 52,000원으로, 서준은 24,000원으로 [수정]해 거의 동시에 저장한다.
  - (b) 서준의 휴대폰에서 저장 버튼이 두 번 눌렸다(느린 네트워크에서 연타). 같은 `Idempotency-Key`로 요청 2개가 간다.
  - (c) 지민이 SC-02의 중고 거래 수입(#2683)을 [취소]하고, 다른 탭에서 한 번 더 [취소]를 누른다.
- **기대 동작**:
  - (a) 먼저 커밋한 수정만 반영(201)되고, 나중 사람은 409 `ALREADY_AMENDED`(도착이 늦어 원 전표가 이미 수정된 뒤면 409 `NOT_EDITABLE`)를 받아 최신 내용을 다시 본다.
  - (b) 전표는 1개만 생긴다. 두 번째 요청은 200 + `Idempotent-Replayed: true`로 같은 전표 번호를 받는다.
  - (c) 두 번째 취소는 409다.

**진행 흐름**

1. 상세 화면 `/ledgers/1/entries/2701`은 분개 라인과 정정 이력을 보여 준다 (FUNC-22, QRY-24).
2. [수정]은 원 전표를 **고치지 않는다** (FUNC-21). 한 트랜잭션에서 다음을 실행한다.
   - 대상 확인 (QRY-21)
   - 역분개 헤더 (QRY-22, `reverses_entry_id = 2701`)
   - 차대를 뒤집은 라인 (QRY-23)
   - 새 전표 (QRY-15, `amends_entry_id = 2701`)와 라인 (QRY-16)
3. `uq_entry_reverses` 때문에 원 전표 하나에 역분개는 하나뿐이다.
   - (a)에서 서준의 역분개 INSERT는 지민의 트랜잭션이 끝날 때까지 기다린다.
   - 지민이 COMMIT하면 서준은 23505로 실패하고 409를 받는다. version 컬럼이나 `SELECT FOR UPDATE` 없이 UNIQUE 제약이 판정한다.
   - 서준의 화면은 409를 받으면 상세를 다시 불러와 "수정됨 → #2704(52,000원)"를 보여 준다.
4. 커밋 시 지연 트리거가 역분개가 **정확히** 뒤집혔는지, 수정 전표에 짝이 되는 역분개가 있는지 확인한다.
5. (b) 입력 창이 열릴 때 만든 `Idempotency-Key`가 헤더의 `request_id`가 된다.
   - 두 번째 요청은 `uq_entry_request`에서 기다렸다가 23505로 실패한다.
   - 서버는 QRY-18로 먼저 저장된 전표를 찾아 200과 `Idempotent-Replayed: true`로 돌려준다.
   - 화면은 첫 응답을 받으면 버튼을 비활성화하지만, 이 처리는 DB가 보장하므로 버튼 처리가 실패해도 안전하다.
6. (c) 이미 역분개가 있는 전표는 QRY-21이 0행이므로 409 `NOT_EDITABLE`이다. 수입 취소로 통장이 부족해지면 트리거가 거부한다.

**실행 예시** (`tests/run_concurrent.py amend 2701`, `double-submit`)

```http
# [화면] 전표 #2701 상세
GET /api/ledgers/1/entries/2701
→ 200 {"entry_id": 2701, "entry_date": "2026-11-08", "kind": "EXPENSE", "description": "저녁", "merchant": "교촌치킨",
       "created_by": "김지민", "reversed_by": null, "tags": [],
       "lines": [{"line_no": 1, "account": "신한카드", "debit": 0, "credit": 48000},
                 {"line_no": 2, "account": "외식", "debit": 48000, "credit": 0}]}

# (a) [화면] 지민: [수정] 52,000 → [저장]   /   서준: [수정] 24,000 · 메모 반반 나눔 → [저장]   ← 같은 순간
[지민] POST /api/ledgers/1/entries/2701/amend {"kind": "EXPENSE", "wallet_id": 103, "splits": [{"account_id": 12, "amount": 52000}], …}
       → 201 {"reversal_entry_id": 2702, "new_entry_id": 2704,
              "balances": [{"account_id": 103, "name": "신한카드", "balance": 2345800}]}
[서준] POST /api/ledgers/1/entries/2701/amend {… "amount": 24000, "description": "반반 나눔"}
       → 409 {"error": "ALREADY_AMENDED", "message": "다른 구성원이 먼저 수정·취소했습니다. 최신 내용을 확인하세요"}
# [화면] (서준) 대화상자 → [최신 내용 보기] → GET …/entries/2701 → {"reversed_by": 2702, …} "수정됨 → #2704"

# (b) [화면] 서준: [+ 지출] 신한카드 · 카페·간식 4,500 · 메가커피 → [저장] 연타
POST /api/ledgers/1/entries   Idempotency-Key: 7d2e…   {…, "amount": 4500, "merchant": "메가커피"}
→ 201 {"entry_id": 2705, …, "balances": [{"account_id": 103, "name": "신한카드", "balance": 2350300}]}
POST /api/ledgers/1/entries   Idempotency-Key: 7d2e…   (같은 내용)
→ 200  Idempotent-Replayed: true
{"entry_id": 2705, "replayed": true}
# [화면] 토스트 1번 "전표 #2705 저장" (두 번째 응답은 같은 전표라 무시)

# (c) [화면] 지민: 전표 #2683 상세 › [취소] → 확인
POST /api/ledgers/1/entries/2683/cancel
→ 201 {"reversal_entry_id": 2707, "balances": [{"account_id": 102, "name": "국민 생활비통장", "balance": 34174920}]}
POST /api/ledgers/1/entries/2683/cancel        (다른 탭에서 한 번 더)
→ 409 {"error": "NOT_EDITABLE", "message": "이미 취소되었거나 정정할 수 없는 전표입니다 (#2683)"}
```

**결과**

- (a) 역분개 #2702와 수정 전표 #2704가 추가된다. #2701은 그대로 남아 "수정됨"으로 표시되고, 카드는 +4,000만 바뀐다. 검색에는 #2704만 나온다.
- (b) 전표는 #2705 하나다.
- (c) 역분개 #2707이 생기고 통장 −45,000. 두 번째 취소는 아무것도 남기지 않는다. (TEST-12 ~ TEST-14)

---

### SC-11. 권한 없는 변경과 규칙 위반 입력을 DB가 거부 (예외: 권한·제약조건 위반)

- **사용자**: 김하늘(VIEWER), 박서준(EDITOR), 김지민(OWNER, 남의 가계부 접근), 개발자(앱을 거치지 않고 psql로 `moa_app`/`moa_owner` 접속)
- **상황**: 화면에서는 권한 밖 버튼이 숨겨져 있다. 그래서 개발자 도구·curl로 **API를 직접** 호출하고, 앱 코드에 검사가 빠진 상황을 흉내 내어 **SQL도 직접** 보낸다.
- **기대 동작**: 권한 밖 쓰기는 RLS나 GRANT가 거부하고, 앱은 그 거부를 403으로 알린다. 권한 밖 읽기는 DB 수준에서 0행이다. 규칙 위반은 FastAPI 입력 검증(422)이나 DB 제약·트리거가 거부한다. 어떤 경우에도 데이터는 바뀌지 않는다.

**진행 흐름**

1. 앱(FastAPI)이 직접 하는 검사는 세 가지뿐이다.
   - 로그인했는가 (FUNC-36, 401)
   - 이 가계부의 구성원인가 (FUNC-04, 403 `NOT_A_MEMBER`)
   - 입력 형식 (Pydantic, 422)
2. **역할별 쓰기 권한은 앱이 검사하지 않는다.** SQL을 그대로 보내고, RLS가 거부하면 FUNC-37이 SQLSTATE 42501을 403 `FORBIDDEN`으로 바꾼다. 응답의 `detail.db`에 DB가 거부한 이유가 그대로 들어 있다.
3. 앱 계정 `moa_app`에는 GRANT가 없는 동작(balance 수정, 원장 UPDATE/DELETE, DDL)이 아예 없다. 원장 수정은 소유자 계정이 해도 append-only 트리거가 막는다.

| 시도 | 경로 | 막는 장치 | 결과 |
|---|---|---|---|
| 하늘(VIEWER)이 지출 저장 | API | RLS `p_entry_insert` | 403 FORBIDDEN |
| 서준(EDITOR)이 지갑 추가 / 구성원 초대 / 예산 설정 | API | RLS (OWNER만) | 403 FORBIDDEN |
| 지민이 시스템 계정 추가 / 정합성 점검 / 정기 거래 실행 | API | RLS `is_admin()` / 관리자 확인 | 403 |
| 지민이 가계부 2(남의 것) 조회 | API | 구성원 확인 | 403 NOT_A_MEMBER |
| 위와 같은 조회를 앱 검사 없이 SQL로 | psql(moa_app, user 2) | RLS USING | **0행** |
| `app.user_id` 없이 조회 | psql(moa_app) | RLS (app_uid() NULL) | **0행** |
| 작성자를 남으로 위조해 INSERT | psql(moa_app, user 3) | RLS `created_by = app_uid()` | 거부 |
| 가계부 1 전표에 가계부 2 계정(201) 사용 | API / psql | QRY-14(RLS로 안 보임) → 422, 직접 SQL은 트리거 | 422 / 거부 |
| 금액 −5,000 / size=500 / sort에 SQL 문자열 / 역할에 OWNER | API | Pydantic (gt=0, le=100, Literal) | 422 VALIDATION_ERROR |
| 쿠키 없이 호출 | API | 세션 확인 | 401 NOT_AUTHENTICATED |
| `UPDATE account SET balance = …` | psql(moa_app) | 컬럼 GRANT 없음 | permission denied |
| `UPDATE journal_line` / `DELETE FROM journal_entry` | psql(moa_app) | GRANT 없음 | permission denied |
| `SELECT password_hash FROM app_user` / `CREATE TABLE …` | psql(moa_app) | GRANT 없음 | permission denied |
| `UPDATE journal_line` | psql(**moa_owner**) | append-only 트리거 | 거부 |
| 한 라인에 차변·대변 동시 / 지출 전표에 자본·수익 계정 / 어긋난 역분개 | psql(moa_app) | CHECK, 트리거, COMMIT 시 `entry_shape`·`reversal_mirror` | 거부 |
| 11월 전체 예산 하나 더 / 3단계 계정 | psql / API | `uq_budget_month`, 트리거 | 거부 / 422 |

**실행 예시**

```http
# 하늘(VIEWER) — 화면에 [+ 지출]이 없지만 개발자 도구로
POST /api/ledgers/1/entries {"kind": "EXPENSE", "wallet_id": 101, "splits": [{"account_id": 12, "amount": 5000}], …}
→ 403 {"error": "FORBIDDEN", "message": "권한이 없습니다",
       "detail": {"db": "new row violates row-level security policy for table \"journal_entry\""}}

# 서준(EDITOR)
POST /api/ledgers/1/wallets  {"name": "몰래 통장", "wallet_type": "BANK"}
→ 403 {"error": "FORBIDDEN", …, "detail": {"db": "new row violates row-level security policy for table \"account\""}}
POST /api/ledgers/1/members  {"email": "minho@example.com", "role": "EDITOR"}
→ 403 {"error": "FORBIDDEN", …, "detail": {"db": "… for table \"ledger_member\""}}

# 지민 — 남의 가계부, 남의 계정, 잘못된 입력
GET  /api/ledgers/2/entries?from=2026-01-01&to=2026-12-31
→ 403 {"error": "NOT_A_MEMBER", "message": "이 가계부의 구성원이 아닙니다"}
POST /api/ledgers/1/entries {"wallet_id": 201, …}
→ 422 {"error": "INVALID_ACCOUNT", "message": "사용할 수 없는 계정이 있습니다"}
GET  /api/ledgers/1/entries?from=2026-01-01&to=2026-12-31&sort=amount;%20DROP%20TABLE%20x&size=500
→ 422 {"error": "VALIDATION_ERROR", "message": "입력값을 확인하세요",
       "detail": [{"field": "sort", "message": "Input should be 'date_desc', 'date_asc', 'amount_desc' or 'amount_asc'"},
                  {"field": "size", "message": "Input should be less than or equal to 100"}]}
POST /api/admin/accounts {"name": "보험2", "account_type": "EXPENSE", "parent_id": 6}
→ 403 {"error": "FORBIDDEN", …, "detail": {"db": "new row violates row-level security policy for table \"account\""}}

# 쿠키 없이
POST /api/ledgers/1/entries … → 401 {"error": "NOT_AUTHENTICATED", "message": "로그인이 필요합니다"}
```

```bash
# 앱 코드에 구성원 검사가 빠졌다고 가정하고 같은 일을 SQL로 (moa_app 계정)
$ psql -U moa_app -d moa <<'SQL'
BEGIN; SELECT set_config('app.user_id', '2', true);
SELECT count(*) FROM journal_entry WHERE ledger_id = 2;            -- 0  (지민은 가계부 2 구성원 아님)
UPDATE account SET balance = balance + 100000 WHERE account_id = 101;
SQL
 count
-------
     0
ERROR:  permission denied for table account

$ psql -U moa_owner -d moa -c "UPDATE journal_line SET debit = 1 WHERE line_id = 1;"
ERROR:  원장(journal_line)은 수정·삭제할 수 없습니다. 역분개 전표로 정정하세요

$ psql -U moa_app -d moa -f tests/sql/violations_ledger.sql
ERROR:  다른 가계부의 계정(201)으로 분개할 수 없습니다
ERROR:  new row for relation "journal_line" violates check constraint "ck_line_amount"
ERROR:  자본 계정은 기초 잔액 전표에서만 쓸 수 있습니다
ERROR:  전표 …의 분개가 유형(EXPENSE)에 맞지 않습니다
ERROR:  역분개 전표 …는 원 전표 101의 차변·대변을 정확히 뒤집어야 합니다
```

**결과**

모든 시도가 401/403/422로 끝나거나, DB에서 거부되거나 0행이다. 어느 테이블에도 행이 추가·변경되지 않는다. 화면의 버튼 숨김과 앱의 구성원 확인은 사용 편의를 위한 것이고, 실제 보안 경계는 DB(RLS·GRANT·트리거)다. (TEST-15 ~ TEST-20)

---

### SC-12. 시스템 계정 추가와 잔액–원장 정합성 점검

- **사용자**: 운영자 (ADMIN). 점검 질의는 감사 계정 `moa_audit`로 실행한다.
- **상황**: 사용자 요청이 많은 "건강·의료 > 보험" 계정을 시스템 기본으로 추가하고, 월 1회 정합성 점검을 한다.
- **목표**: 반정규화된 `account.balance`가 원장 합계와 같은지, 차대가 맞지 않는 전표가 없는지, 시산표가 맞는지 확인한다. 불일치가 있으면 보고만 하고 자동 보정은 하지 않는다.

**진행 흐름**

1. 관리자 화면 `/admin` → [시스템 계정] 탭에서 보험을 추가한다 (FUNC-15, QRY-10, ledger_id NULL). RLS `is_admin()`이 통과하고, 모든 가계부의 계정 트리에 바로 나타난다.
2. [정합성 점검] 탭의 [점검 실행]을 누른다 (FUNC-33).
   - 서버는 `is_admin()`을 확인한 뒤 **`moa_audit` 계정 연결**로 REPEATABLE READ READ ONLY 한 스냅샷에서 다음 세 질의를 실행한다.
     - QRY-40 잔액 대조
     - QRY-41 불균형 전표
     - QRY-42 시산표
   - 화면에는 세 결과를 카드로 보여 준다. 불일치가 있으면 빨간 표가 나온다.
3. (TEST-28) 테스트 DB에서 `moa_owner`로 현금 지갑 balance를 +5,000 변조한 뒤 다시 점검하면 그 지갑이 보고된다. 원장은 그대로이므로 시산표는 맞고, **잔액 컬럼만 틀어졌다**는 것까지 구분된다.

**실행 예시**

```http
# [화면] /admin › 시스템 계정 › [추가] 상위 건강·의료 · 이름 보험
POST /api/admin/accounts {"name": "보험", "account_type": "EXPENSE", "parent_id": 6}
→ 201 {"account_id": 206, "scope": "SYSTEM"}

# [화면] /admin › 정합성 점검 › [점검 실행]
GET /api/admin/integrity
→ 200
{"balance_mismatches": [], "unbalanced_entries": [],
 "trial_balance": [{"ledger": "1",    "type": "합계", "debit_total": 385040932, "credit_total": 385040932, "diff": 0},
                   {"ledger": "2",    "type": "합계", "debit_total": 13800000,  "credit_total": 13800000,  "diff": 0},
                   {"ledger": "전체", "type": "합계", "debit_total": 398840932, "credit_total": 398840932, "diff": 0}]}
# [화면] 초록 카드 3개 "잔액 불일치 없음 · 불균형 전표 없음 · 시산표 차이 0"

# 테스트 DB에서만: psql -U moa_owner -c "UPDATE account SET balance = balance + 5000 WHERE account_id = 101;"
GET /api/admin/integrity
→ 200
{"balance_mismatches": [{"ledger_id": 1, "account_id": 101, "name": "현금 지갑", "stored": 8000, "ledger_sum": 3000, "diff": 5000}],
 "unbalanced_entries": [], "trial_balance": [… "diff": 0 …]}
# [화면] 빨간 카드 "잔액 불일치 1건: 현금 지갑 저장 8,000 / 원장 3,000 / 차이 +5,000"

# (지민이 호출하면) → 403 {"error": "FORBIDDEN", "message": "관리자만 사용할 수 있습니다"}
```

**결과**

- `account`에 시스템 계정 1행이 추가된다. 점검은 읽기 전용이다.
- 불일치가 나오면 원장이 원본이므로, 운영자가 원인을 조사한 뒤 소유자 계정으로 `balance`를 원장 합계에 맞춘다.

---

## 4. 시스템 구조

### 4.1 구성 요소

```
 [브라우저 (PC·휴대폰)]
   │  HTML 페이지 요청 (GET /ledgers/1 …)          ← Jinja2 템플릿으로 렌더링한 화면
   │  JSON API 호출 (fetch /api/…)                 ← 버튼·폼·차트 데이터
   │  쿠키 moa_session (서명, HttpOnly, SameSite=Lax)
   ▼
 ┌───────────────────────────── FastAPI 앱 (uvicorn) ─────────────────────────────┐
 │ src/main.py        앱 생성, SessionMiddleware, 예외 핸들러(FUNC-37: SQLSTATE→HTTP) │
 │ src/pages.py       화면 라우트 GET /, /signin, /ledgers/{id}/… → 템플릿          │
 │ src/api/*.py       JSON API /api/… (Pydantic 입력 검증, OpenAPI 자동 문서 /docs)  │
 │   Depends(current_user) FUNC-36 → get_member_role FUNC-04 → 서비스 함수         │
 │ src/services/*.py  FUNC-01~35, 38 (분개 규칙·트랜잭션 경계. 권한 판정은 DB에 맡김)│
 │ src/db.py          FUNC-03 transaction(): 연결 풀 → BEGIN → set_config(        │
 │                    'app.user_id') → lock_timeout 3s → … → COMMIT / ROLLBACK     │
 └──────┬──────────────────────────────┬────────────────────────────┬────────────┘
        │ moa_app (RLS 적용)            │ moa_audit (읽기 전용)       │ moa_batch
        │                              │  관리자 정합성 점검          │  관리자 [지금 실행]
        ▼                              ▼                            ▼
 ┌──────────────────────────────────────────────────────────────────────────────┐
 │ PostgreSQL 16  DB: moa (소유자 moa_owner)                                    │
 │  테이블 10 · RLS 정책 25 · 트리거 8 (원장 검사·잔액·예산·append-only)          │
 │  보안 함수: app_uid · my_ledger_ids · is_admin · auth_password_hash ·        │
 │            create_ledger                                                    │
 └──────────────────────────────────────────────────────────────────────────────┘
        ▲ moa_batch
 [cron 매일 00:10] python -m src.jobs.recurring   (웹 서버와 별개의 배치 프로세스, FUNC-32)
```

| 구성 요소 | 역할 | 사용 기술 |
|---|---|---|
| Web UI (화면) | 로그인·가입, 내 가계부, 가계부 홈(예산 막대·지갑 카드·최근 전표), 전표 입력 창(지출·수입·이체·분할), 거래 검색, 전표 상세(분개·정정 이력·수정·취소), 예산, 보고서(차트), 설정(지갑·계정·구성원·정기 거래), 관리자 | HTML/CSS, Jinja2 템플릿(FastAPI가 렌더링), 바닐라 JavaScript `fetch`, Chart.js |
| FastAPI 앱 | 화면 라우트와 JSON API를 한 앱에서 제공. 세션 쿠키 인증, Pydantic 입력 검증, 오류 응답 통일, OpenAPI 문서(`/docs`, 개발 모드만) | Python 3.12, FastAPI, Starlette SessionMiddleware(itsdangerous 서명), uvicorn |
| 서비스 계층 | 분개 규칙(FUNC-16), 트랜잭션 경계, 오류 변환. 역할별 권한 판정은 하지 않음(DB가 함) | psycopg 3 `RawCursor` + 서버 측 Prepared Statement(명세의 `$1` SQL을 그대로 실행), argon2-cffi |
| DB 접속 모듈 | 계정별 연결 풀(moa_app·moa_batch·moa_audit), `transaction()` 헬퍼 | psycopg_pool(moa_app 10개). API 함수는 동기 `def` → FastAPI가 스레드 풀에서 실행하므로 요청마다 연결이 따로 쓰임. 연결 차례는 이벤트 루프의 세마포어에서 기다린다(스레드 풀 고갈 방지, 7단계) |
| 정기 거래 실행기 | cron 배치 + 관리자 화면 버튼. 같은 함수 FUNC-32 | `python -m src.jobs.recurring` (moa_batch) |
| DBMS | 원장 규칙(차대 균형·잔액·예산·불변)을 트리거로, 권한을 RLS·GRANT로 강제 | PostgreSQL 16 (로컬 검증 16.15) |
| 테스트 도구 | API 테스트(같은 프로세스), 실제 서버 대상 동시 요청 재현, 장애 주입 헤더, EXPLAIN 비교 | pytest + FastAPI `TestClient`, `tests/run_concurrent.py`(httpx + `threading.Barrier`), `tests/explain_compare.py`(EXPLAIN 비교), `tests/demo_run.py`(시연 리허설), psql |

**화면 목록** (페이지 라우트는 HTML을 돌려주고, 데이터는 화면이 JSON API로 불러옴)

| 화면 (URL) | 주요 요소 | 사용하는 API | 보이는 조건 |
|---|---|---|---|
| `/signup`, `/signin` | 가입·로그인 폼 | `POST /api/auth/signup`, `POST /api/auth/signin` | 누구나 |
| `/` 내 가계부 | 가계부 카드(역할·구성원 수·마지막 전표일), [새 가계부] | `GET/POST /api/ledgers` | 로그인 |
| `/ledgers/{id}` 홈 | 이번 달 예산 막대, 지갑 카드·순자산, 최근 전표 10개, [+ 지출] [+ 수입] [이체] | `GET …/budgets/{month}`, `GET …/wallets`, `GET …/entries` | VIEWER 이상 (입력 버튼은 EDITOR 이상) |
| 전표 입력 창 (모달) | 유형 탭, 지갑·계정 트리, 금액, [+ 계정 추가](분할), 날짜·가맹점·메모·태그 | `POST …/entries` (+ `Idempotency-Key`) | EDITOR 이상 |
| `/ledgers/{id}/entries` 거래 | 필터 바(기간·유형·계정·금액·키워드·태그·정렬), 표, 합계 줄, 페이지 | `GET …/entries?…` | VIEWER 이상 |
| `/ledgers/{id}/entries/{eid}` 상세 | 분개 표(차변·대변), 정정 이력, [수정] [취소] | `GET …/entries/{eid}`, `POST …/amend`, `POST …/cancel` | VIEWER 이상 (버튼은 EDITOR 이상) |
| `/ledgers/{id}/budgets/{yyyy-mm}` 예산 | 예산 표·막대(WARN 노랑, OVER 빨강, 엄격 🔒), [지난달에서 복사], [예산 추가], [금액 수정] | `GET/PUT …/budgets/{month}`, `POST …/copy-from/{src}` | VIEWER 이상 (편집은 OWNER) |
| `/ledgers/{id}/report?month=` 보고서 | 손익 꺾은선, 비용 도넛·순위표, 구성원 막대, 태그 표, 재무상태 표 | `GET …/report?month=` | VIEWER 이상 |
| `/ledgers/{id}/settings` 설정 | [지갑] [계정과목] [구성원] [정기 거래] 탭, 정기 거래 목록·[중지] | `POST …/wallets`, `…/accounts`, `…/members`, `GET·POST …/recurring-rules`, `POST …/recurring-rules/{rid}/deactivate` | VIEWER 이상 읽기 전용 (변경 폼·버튼은 OWNER) |
| `/admin` 관리자 | [시스템 계정] [정기 거래 지금 실행] [정합성 점검] | `POST /api/admin/accounts`, `POST /api/admin/recurring/run`, `GET /api/admin/integrity` | ADMIN |

화면의 버튼 숨김은 편의 기능일 뿐입니다. 숨겨진 API를 직접 호출해도 권한 판정은 DB가 합니다(SC-11).

**JSON API 목록** (전체 스키마는 `/docs`의 OpenAPI 문서)

| 메서드 · 경로 | 함수 | 성공 | 대표 오류 |
|---|---|---|---|
| `POST /api/auth/signup` | FUNC-01 | 201 | 409 EMAIL_TAKEN, 422 |
| `POST /api/auth/signin` · `POST /api/auth/signout` | FUNC-02 · FUNC-38 | 200 (Set-Cookie) · 204 | 401 SIGNIN_FAILED |
| `GET /api/ledgers` · `POST /api/ledgers` | FUNC-09 · FUNC-05 | 200 · 201 | 401 |
| `POST /api/ledgers/{id}/members` · `PATCH`·`DELETE …/members/{uid}` | FUNC-06 · 07 · 08 | 201 · 200 · 204 | 403, 404 USER_NOT_FOUND, 409 |
| `GET`·`POST /api/ledgers/{id}/wallets` | FUNC-11 · FUNC-10 | 200 · 201 | 403 |
| `GET`·`POST /api/ledgers/{id}/accounts`, `POST …/accounts/{aid}/deactivate` | FUNC-13 · 12 · 14 | 200 · 201 · 200 | 403, 422 |
| `POST /api/ledgers/{id}/entries` (`Idempotency-Key`) | FUNC-18 | 201 (재전송은 200 + `Idempotent-Replayed`) | 403, 409 INSUFFICIENT_BALANCE·BUDGET_EXCEEDED, 422 UNBALANCED_ENTRY·INVALID_TAG·INVALID_ACCOUNT |
| `GET /api/ledgers/{id}/entries?from&to&kind&account&min&max&q&tag&sort&page&size` | FUNC-23 | 200 | 422 |
| `GET /api/ledgers/{id}/entries/{eid}` | FUNC-22 | 200 | 404 |
| `POST …/entries/{eid}/cancel` · `POST …/entries/{eid}/amend` | FUNC-20 · FUNC-21 | 201 | 409 ALREADY_AMENDED·NOT_EDITABLE·INSUFFICIENT_BALANCE |
| `GET`·`PUT /api/ledgers/{id}/budgets/{month}`, `POST …/budgets/{month}/copy-from/{src}` | FUNC-26 · 24 · 25 | 200 · 201/200 · 200 | 403, 422 |
| `GET /api/ledgers/{id}/report?month=` | FUNC-34 | 200 | 503 (5초 초과) |
| `POST /api/ledgers/{id}/recurring-rules` | FUNC-31 | 201 | 403, 422 |
| `POST /api/admin/accounts` · `POST /api/admin/recurring/run?date=` · `GET /api/admin/integrity` | FUNC-15 · 32 · 33 | 201 · 200 · 200 | 403 |

**오류 → HTTP 상태 변환** (FUNC-37). 모든 경우 트랜잭션은 이미 ROLLBACK된 상태이고, 응답 본문은 `{"error", "message", "detail"}`입니다.

| 원인 | HTTP | error 코드 |
|---|---|---|
| 세션 없음 / 로그인 실패 | 401 | NOT_AUTHENTICATED / SIGNIN_FAILED |
| 구성원 아님(앱 확인) | 403 | NOT_A_MEMBER |
| SQLSTATE 42501 (RLS 거부·GRANT 없음) | 403 | FORBIDDEN (`detail.db`에 DB 메시지) |
| 리소스 없음 | 404 | NOT_FOUND / USER_NOT_FOUND |
| 23514 + `ck_account_balance` | 409 | INSUFFICIENT_BALANCE |
| 23514 + `strict_budget` | 409 | BUDGET_EXCEEDED |
| 23505 + `uq_entry_reverses` / 이미 취소된 전표 | 409 | ALREADY_AMENDED / NOT_EDITABLE |
| 23505 + `uq_entry_request` | **200** | (재전송: 기존 전표 반환, `Idempotent-Replayed: true`) |
| 23505 + `uq_user_email_lower` / 그 밖의 UNIQUE | 409 | EMAIL_TAKEN / DUPLICATE |
| 23514 + `entry_balanced` / `entry_shape`·`reversal_mirror` / `ck_tag_name` / 그 밖의 CHECK·트리거 | 422 | UNBALANCED_ENTRY / INVALID_ENTRY / INVALID_TAG / VALIDATION_ERROR |
| Pydantic 입력 검증 실패 | 422 | VALIDATION_ERROR (`detail`에 필드별 메시지) |
| 트리거 격리 수준 가드 (지출 기록이 READ COMMITTED가 아님, 앱 설정 오류) | 500 | ISOLATION_GUARD |
| 55P03 lock_timeout 3초 / DB 연결 끊김 | 503 + `Retry-After: 1` | BUSY / DB_UNAVAILABLE |

**보안 설정**

- **세션 쿠키:** HttpOnly·SameSite=Lax이고, 운영에서는 `https_only=True`입니다. 로그인 성공 시 세션을 새로 만들고(세션 고정 방지), 로그아웃 시 비웁니다. 값을 한 글자라도 바꾸면 서명 검증에 실패해 401입니다.
  - **알려진 한계:** Starlette 기본 세션은 서버에 상태가 없는 서명 쿠키입니다. 로그아웃해도 그 전에 복사해 둔 쿠키 값은 만료(7일)까지 유효합니다(TEST-30에서 확인).
  - 지금은 `MOA_SECRET_KEY`를 바꿔 모든 세션을 한꺼번에 끊을 수 있습니다.
  - 향후 개선안은 서버 측 세션 테이블(`user_session`: 세션 id, user_id, 만료, 폐기 여부)입니다. 쿠키에는 무작위 세션 id만 넣고, 로그아웃 때 그 행을 폐기 처리합니다.
- **CSRF:** 상태를 바꾸는 API는 모두 JSON 본문만 받습니다(`Content-Type: application/json`). 일반 HTML 폼으로는 보낼 수 없고 SameSite=Lax와 함께 막힙니다. CORS는 열지 않습니다.
- **API 문서:** `/docs`와 `/openapi.json`은 개발 모드에서만 켭니다.
- **장애 주입 헤더:** `X-Moa-Fault`, `X-Moa-Pause`는 `MOA_TEST_MODE=1`일 때만 동작합니다.

### 4.2 테이블 구성

| 테이블 | 설명 | 기본키 | 외래키 | 주요 제약조건 (UNIQUE, CHECK, NOT NULL, 트리거) |
|---|---|---|---|---|
| `app_user` | 사용자 계정 | user_id | — | `UNIQUE (lower(email))`, `CHECK (password_hash LIKE '$argon2id$%')`, 역할 CHECK, 이메일 형식 CHECK |
| `ledger` | 가계부 | ledger_id | — | 이름 CHECK. 생성은 `create_ledger()`로만 |
| `ledger_member` | 가계부–사용자 소속과 역할 (M:N) | (ledger_id, user_id) | ledger_id → ledger, user_id → app_user | `CHECK (role IN ('OWNER','EDITOR','VIEWER'))`, 부분 UNIQUE `(ledger_id) WHERE role = 'OWNER'` |
| `account` | 계정과목(자산·부채·자본·수익·비용) + 지갑 잔액 | account_id | ledger_id → ledger (NULL = 시스템), (parent_id, account_type) → account(account_id, account_type) | `ck_account_wallet`(유형 ↔ 지갑 종류), `CHECK ((wallet_type IS NULL) = (balance IS NULL))`, `CHECK (balance >= 0 OR wallet_type = 'CARD')`, 자본·자산·부채는 ledger_id 필수, 부분 UNIQUE(가계부당 자본 1개), `UNIQUE NULLS NOT DISTINCT (ledger_id, parent_id, name)`, `normal_side` 생성 컬럼, 트리거 `trg_account_guard`(2단계, balance 초기화) |
| `journal_entry` | 전표(거래 1건) | entry_id | ledger_id → ledger, (reverses_entry_id, ledger_id)·(amends_entry_id, ledger_id) → journal_entry(entry_id, ledger_id), recurring_id → recurring_rule, created_by → app_user | `ck_entry_kind`, `CHECK ((entry_kind = 'REVERSAL') = (reverses_entry_id IS NOT NULL))`, `UNIQUE (reverses_entry_id)`, `UNIQUE (amends_entry_id)`, `UNIQUE (request_id)`, `UNIQUE (recurring_id, entry_date)`, 지연 트리거 `trg_entry_balanced`, append-only 트리거 |
| `journal_line` | 분개 라인(차변 또는 대변) | line_id | (entry_id, ledger_id) → journal_entry(entry_id, ledger_id), account_id → account | `CHECK (debit ≥ 0 AND credit ≥ 0 AND (debit = 0) <> (credit = 0) AND ≤ 1조)`, `UNIQUE (entry_id, line_no)`, `UNIQUE (entry_id, account_id)`, 트리거 `trg_line_validate`·`trg_line_post`·지연 `trg_line_balanced`, append-only |
| `tag` | 가계부별 태그 | tag_id | ledger_id → ledger | `UNIQUE (ledger_id, name)`, `CHECK (name ~ '^[^[:space:]#,]+$')` |
| `entry_tag` | 전표–태그 (M:N) | (entry_id, tag_id) | entry_id → journal_entry, tag_id → tag | — |
| `budget` | 월 예산 (account_id NULL = 월 전체) | budget_id | ledger_id → ledger, (account_id, account_type) → account(account_id, account_type), created_by → app_user | `UNIQUE NULLS NOT DISTINCT (ledger_id, budget_month, account_id)`, `CHECK (account_type = 'EXPENSE')`, 월 1일 CHECK, 금액·알림 비율 CHECK, 트리거 `trg_budget_guard`(대분류만, 같은 가계부) |
| `recurring_rule` | 월 단위 정기 전표 템플릿 | recurring_id | ledger_id → ledger, wallet_account_id·category_account_id → account, created_by → app_user | `CHECK (entry_kind IN ('INCOME','EXPENSE'))`, `CHECK (day_of_month BETWEEN 1 AND 31)`, 금액·기간 CHECK |

**관계와 카디널리티** (ERD 요약)

- `app_user` 1 — 0..N `ledger_member` N..1 — 1 `ledger`: 사용자–가계부 M:N
- `ledger` 1 — 1..N `account`(자본 1개 포함), 0..N `journal_entry`·`budget`·`tag`·`recurring_rule`
- `journal_entry` 1 — **2..N** `journal_line` N..1 — 1 `account`: 전표와 계정의 M:N을 분개 라인이 연결한다. 라인이 2개 이상이라는 하한은 지연 트리거가 강제한다.
- `journal_entry` 0..1 — 0..1 `journal_entry`: 역분개(reverses), 수정(amends) 자기참조 1:1
- `account` 0..1 — 0..N `account`: 상위–하위 계정 자기참조
- `journal_entry` N — M `tag` (`entry_tag`)
- `recurring_rule` 1 — 0..N `journal_entry`

**정규화 수준: 3NF(대부분 BCNF)**

주요 함수 종속은 다음과 같습니다.

- `journal_line`: line_id → 전부. (entry_id, line_no)와 (entry_id, account_id)도 후보키다.
- `journal_entry`: entry_id → 전부. request_id, reverses_entry_id, amends_entry_id, (recurring_id, entry_date)는 각각 후보키(NULL 허용 UNIQUE)다.
- `account`: account_id → 전부. (ledger_id, parent_id, name)도 후보키다. `normal_side`는 `account_type`에서 결정되는 생성 컬럼이라 저장 이상이 생기지 않는다.
- `budget`: (ledger_id, budget_month, account_id) → amount, alert_ratio, is_strict.

**의도한 반정규화**

| 항목 | 이유 | 위험 | 대책 |
|---|---|---|---|
| `account.balance` (지갑 라인 합계) | 잔액 조회를 라인 전체 합산 없이 처리. 무엇보다 **조건부 UPDATE로 동시 지출을 막는 기준 행**이 필요(SC-07) | 원장과 어긋나는 갱신 이상 | ① 트리거만 갱신(SECURITY DEFINER), ② 앱 계정에 컬럼 권한 없음, ③ CHECK, ④ 대조 쿼리 QRY-40·시산표 QRY-42(SC-12) |
| `journal_line.ledger_id` (entry_id → ledger_id 이행 종속) | RLS 정책을 라인 테이블에서 바로 판정(조인 없이). 다른 가계부 계정 검사 | 라인과 전표의 가계부 불일치 | 복합 FK `(entry_id, ledger_id) → journal_entry(entry_id, ledger_id)`가 불일치를 원천 차단 |
| `budget.account_type` (항상 'EXPENSE'인 상수 컬럼) | "예산은 비용 계정에만"을 복합 FK로 표현 | 없음 | CHECK로 값 고정 |

전표 금액(`SUM(debit)`)과 예산 사용액은 저장하지 않고 매번 라인에서 계산합니다. 역분개·수정이 생겨도 따로 동기화할 필요가 없게 하기 위해서입니다.

**단식 기록 설계안과 비교**

| 항목 | 단식 설계안 `txn` (검토 후 제외) | 복식 `journal_entry` + `journal_line` (채택) |
|---|---|---|
| 이체 | `to_account_id` 예외 컬럼, `txn_type <> 'TRANSFER'` 조건 필요 | 지갑끼리의 일반 전표. 손익 집계에서 자동 제외 |
| 분할 결제 | 불가(거래 2개로 나눔) | 라인 여러 개 |
| 수정·삭제 | UPDATE/DELETE + version | 역분개 + 새 전표, `UNIQUE(reverses_entry_id)`로 동시성 판정 |
| 잔액 검증 | 기초 잔액 + 유형별 CASE 합산 | 라인 합계 하나(정상 방향)로 계산, 시산표까지 |
| 권한 | 앱 함수(require_role) | RLS + GRANT + 트리거 |

### 4.3 트랜잭션·동시성 처리

API 요청 하나가 기본적으로 트랜잭션 하나이고(정기 거래 실행만 규칙마다 별도 트랜잭션), 모든 트랜잭션은 FUNC-03으로 시작합니다. 순서는 `BEGIN` → `set_config('app.user_id', …, true)` → `SET LOCAL lock_timeout = '3s'`입니다.

FastAPI 쪽 처리는 다음과 같습니다.

- **요청과 트랜잭션:** API 함수는 동기 `def`로 만들었습니다. FastAPI가 스레드 풀에서 실행하므로 요청마다 DB 연결과 트랜잭션이 따로 잡히고, 두 사람의 동시 요청은 실제로 두 DB 세션으로 경합합니다(SC-07·08·10 재현 조건).
- **커밋 시점:** 함수가 정상으로 끝나야 COMMIT하고 응답을 만듭니다. 그래서 201을 받은 전표는 반드시 저장된 것입니다. 예외가 나면 ROLLBACK한 뒤 FUNC-37이 HTTP 상태로 바꿉니다.
- **잠금 대기:** `lock_timeout` 3초를 넘기면 55P03이 나고, 503 BUSY(`Retry-After: 1`)로 응답합니다. 화면은 1초 뒤 한 번만 자동 재시도합니다. 같은 `Idempotency-Key`로 다시 보내므로 이중 저장이 없습니다.
- **세션 사용자 초기화:** `set_config(…, true)`는 트랜잭션 범위 설정입니다. 연결을 풀에 돌려줘도 다음 요청에 이전 사용자 id가 남지 않습니다.

**전역 잠금 순서**는 ① 지갑 계정 행(account_id 오름차순) → ② 엄격 예산 행(budget_id 오름차순)입니다.

- 분개 라인은 항상 한 INSERT 문으로 넣고, 앱이 배열을 "지갑(account_id 순) → 수익·비용" 순서로 정렬합니다(FUNC-17).
- AFTER ROW 트리거는 행 순서대로 실행되므로 이 순서가 그대로 잠금 순서가 됩니다.
- 반대 방향 이체 40쌍(80건)을 동시에 실행해 교착 0건을 확인했습니다(TEST-23).

| 작업 | 트랜잭션 범위 (포함되는 질의 ID) | 격리 수준 · 잠금 방식 | 사용 이유 |
|---|---|---|---|
| 가계부 생성 (FUNC-05) | QRY-03, QRY-05 (함수 안 INSERT 3개) | READ COMMITTED | 소유자·자본 계정 없는 가계부 방지 |
| 지갑 등록 + 기초 잔액 (FUNC-10) | QRY-03, QRY-10, QRY-14~16 | READ COMMITTED | 계정과 OPENING 전표를 함께 처리 |
| 전표 기록: 지출·수입·분할·이체 (FUNC-18) | QRY-03, QRY-14, QRY-15, QRY-16(+트리거), QRY-19~20, QRY-17 → COMMIT(지연 검사) | **READ COMMITTED 필수**(트리거 가드) + 지갑 행 조건부 UPDATE + 엄격 예산 행 `FOR UPDATE` + 커밋 시 차대 검사 | 원자성(SC-09), 잔액 0 미만 방지(SC-07), 예산 초과 방지(SC-08), 차대 균형(BR-01). 예산 경고(QRY-29)는 COMMIT 뒤 별도 조회 |
| 중복 요청 처리 | QRY-15 실패(23505) → 새 트랜잭션에서 QRY-18 | UNIQUE(request_id) 인덱스 대기 | 버튼 연타·재전송에도 1회만 반영(SC-10) |
| 전표 취소 (FUNC-20) | QRY-03, QRY-21, QRY-22, QRY-23 → COMMIT | READ COMMITTED + `UNIQUE(reverses_entry_id)` | 원 전표당 역분개 1개. 행 잠금 없이 UNIQUE가 경합 판정 |
| 전표 수정 (FUNC-21) | QRY-03, QRY-21~23, QRY-14~16 → COMMIT | 위와 같음 + 지연 검사(역분개 대칭, amends 짝) | 갱신 분실 방지(SC-10), 이력 보존 |
| 예산 설정·복사 (FUNC-24, 25) | QRY-27 / QRY-28 (각 단일 문) | `INSERT … ON CONFLICT` | 같은 달·계정 예산 1개(TEST-21) |
| 정기 전표 생성 (FUNC-32) | 규칙마다: QRY-37, QRY-38, QRY-16, QRY-39 | moa_batch, `FOR UPDATE SKIP LOCKED` + `UNIQUE(recurring_id, entry_date)` + `ON CONFLICT DO NOTHING` | 실행기 중복에도 1회(SC-06). 규칙별 트랜잭션이라 한 규칙의 실패가 다른 규칙을 막지 않음 |
| 검색 목록 + 건수 (FUNC-23) | QRY-25, QRY-26 | REPEATABLE READ READ ONLY | 목록과 "총 N개"가 같은 스냅샷 |
| 보고서 (FUNC-34) | QRY-30 ~ QRY-34 | REPEATABLE READ READ ONLY, `statement_timeout 5s` | 다섯 표가 같은 시점. 손익 합 = 비용 비중 합 = 구성원 합 |
| 정합성 점검 (FUNC-33) | QRY-40, QRY-41, QRY-42 | moa_audit, REPEATABLE READ READ ONLY | 점검 중 들어온 전표로 인한 오탐 방지 |

**지출 기록을 READ COMMITTED로 고정한 근거**

엄격 예산 검사는 "예산 행 잠금 → 합계"입니다.

- READ COMMITTED는 문장마다 새 스냅샷을 쓰므로, 잠금을 얻은 뒤의 합계 문장이 먼저 커밋된 지출을 봅니다.
- REPEATABLE READ에서는 트랜잭션 첫 문장에서 스냅샷이 고정됩니다. 그래서 잠금을 기다린 뒤에도 상대 지출을 보지 못하고, 서로 다른 지갑으로 결제하면 둘 다 통과합니다(설계 단계 실험에서 사용액 1,410,000 / 한도 1,400,000 재현).
- 그래서 트리거에 `current_setting('transaction_isolation')` 가드를 넣어, 앱 설정 실수로 격리 수준이 바뀌어도 초과가 생기지 않게 했습니다.

SERIALIZABLE도 이 경우를 막지만 실패 시 재시도 로직이 필요해서, 명시적 잠금을 택했습니다.

### 4.4 인덱스

| 인덱스 | 테이블(컬럼) | 사용하는 질의 ID | 이유 |
|---|---|---|---|
| IDX-01 `idx_entry_ledger_date` | `journal_entry (ledger_id, entry_date DESC, entry_id DESC)` | QRY-09, 25, 26, 29, 30, 31, 32, (트리거 예산 합계) | 목록·집계는 거의 모두 "가계부 + 기간"으로 시작. 이 인덱스로 전표를 좁힌 뒤 라인은 `uq_line_account (entry_id, …)`로 찾는다 |
| IDX-02 `idx_line_account` | `journal_line (account_id, entry_id)` | QRY-11, 34, 40, 41 | 계정별 원장(지갑 내역·재무상태·잔액 대조). account 삭제 시 FK 검사 |
| IDX-04 `idx_entry_tag_tag` | `entry_tag (tag_id, entry_id)` | QRY-33 | PK `(entry_id, tag_id)`의 역방향 |
| IDX-05 `idx_member_user` | `ledger_member (user_id, ledger_id)` | QRY-09, **모든 RLS 정책(`my_ledger_ids`)** | 정책이 매 질의 "내 가계부 id 목록"을 계산할 때 사용 |
| IDX-06 `idx_rr_due` | `recurring_rule (next_run_date) WHERE is_active` | QRY-36 | 실행기가 활성 규칙 중 날짜가 된 것만 |
| IDX-07 `idx_account_ledger` | `account (ledger_id, parent_id)` | QRY-12 | 계정 트리 |
| (UNIQUE) `uq_line_account`, `uq_line_no` | `journal_line (entry_id, …)` | 전표 → 라인 조인 전부, 지연 검사 | 전표별 라인 조회 |
| (UNIQUE) `uq_entry_reverses` | `journal_entry (reverses_entry_id)` | QRY-21, 24, 25 (취소 여부 NOT EXISTS) | 유일성 + 역분개 조회 |
| (UNIQUE) `uq_budget_month` | `budget (ledger_id, budget_month, account_id)` | QRY-27~29, 트리거 예산 잠금 | 유일성 + 월 예산 조회 |
| (UNIQUE) `uq_user_email_lower` | `app_user (lower(email))` | QRY-02, 06 | 대소문자 무시 유일성 + 로그인 |

**인덱스·RLS 전후 비교** (TEST-24~26)

조건: `migrations/perf/seed_perf.sql`로 전표 216,088개 / 분개 라인 432,176개 / 185MB, 가계부 1,250개, PostgreSQL 16.15, `random_page_cost = 1.1`(0004_tuning), 5회 측정 중앙값(캐시가 데워진 상태). 측정 도구: `uv run python -m tests.explain_compare` — 앱이 보내는 SQL을 그대로 `EXPLAIN (ANALYZE, BUFFERS)` 한다. (2026-12-16 측정)

가계부 1 (시드 가계부, 전표 약 2,680개 — 가장 큰 가계부)

| 질의 | IDX-01 없음 | IDX-01 있음 |
|---|---|---|
| QRY-25 전표 목록 첫 페이지 (2026-01~11, 최신순 20개) | Index Only Scan on uq_entry_reverses, Index Scan on uq_entry_ledger, **19.75ms**, 15,262 buffers | Bitmap Heap Scan, Bitmap Index Scan on idx_entry_ledger_date, Index Only Scan on uq_entry_reverses, **8.60ms**, 14,379 buffers |
| QRY-31 월 비용 대분류 집계 (2026-10) | Index Scan on uq_entry_ledger, **4.25ms**, 2,123 buffers | Index Only Scan on idx_entry_ledger_date, **0.97ms**, 1,267 buffers |
| QRY-26 키워드 'GS25' + 23개월 | Index Only Scan on uq_entry_reverses, Index Scan on uq_entry_ledger, **4.76ms**, 2,062 buffers | Bitmap Heap Scan, Bitmap Index Scan on idx_entry_ledger_date, Index Only Scan on uq_entry_reverses, **2.04ms**, 1,258 buffers |

| 같은 질의를 | RLS 없음 (moa_audit) | RLS 적용 (moa_app, user 2) |
|---|---|---|
| QRY-25 전표 목록 첫 페이지 (2026-01~11, 최신순 20개) | 8.23ms | 9.62ms |
| QRY-31 월 비용 대분류 집계 (2026-10) | 1.01ms | 1.48ms |

perf 가계부 (전표 170개 — 보통 크기)

| 질의 | IDX-01 없음 | IDX-01 있음 |
|---|---|---|
| QRY-25 전표 목록 첫 페이지 (2026-01~11, 최신순 20개) | Index Only Scan on uq_entry_reverses, Index Scan on uq_entry_ledger, **4.22ms**, 2,425 buffers | Index Only Scan on uq_entry_reverses, Index Scan on idx_entry_ledger_date, **1.02ms**, 1,277 buffers |
| QRY-31 월 비용 대분류 집계 (2026-10) | Index Scan on uq_entry_ledger, **2.79ms**, 1,215 buffers | Index Only Scan on idx_entry_ledger_date, **0.23ms**, 218 buffers |
| QRY-26 키워드 'GS25' + 23개월 | Index Only Scan on uq_entry_reverses, Index Scan on uq_entry_ledger, **2.73ms**, 1,145 buffers | Bitmap Heap Scan, Bitmap Index Scan on idx_entry_ledger_date, Index Only Scan on uq_entry_reverses, **0.35ms**, 318 buffers |

| 같은 질의를 | RLS 없음 (moa_audit) | RLS 적용 (moa_app, user 1253) |
|---|---|---|
| QRY-25 전표 목록 첫 페이지 (2026-01~11, 최신순 20개) | 1.01ms | 1.33ms |
| QRY-31 월 비용 대분류 집계 (2026-10) | 0.22ms | 0.46ms |

- RLS 정책의 `ledger_id IN (SELECT my_ledger_ids(n))`은 실행 계획에 `hashed SubPlan`으로 붙습니다. 그래서 테이블마다 한 번만 계산되고 인덱스 사용은 그대로입니다.
- 추가 비용은 질의당 0.3~1.4ms이고, 모든 질의가 목표(10ms 미만) 안입니다.
- 측정하면서 고친 것 (7단계)
  - `random_page_cost` 기본값 4에서는 가계부 1의 목록이 `journal_line` 전체를 병렬 순차 스캔해 41ms가 걸렸습니다 → SSD 값 1.1(`0004_tuning.sql`)로 8.6ms.
  - QRY-31(월 비용 집계)은 이번 달·지난달 CTE 2개였는데, RLS가 붙은 moa_app에서 지난달 쪽이 **모든 가계부가 함께 쓰는 시스템 계정**의 라인을 `idx_line_account`로 전부 훑고 RLS로 버리는 계획이 나와 54ms가 걸렸습니다 → "가계부·기간으로 먼저 좁힌 라인(MATERIALIZED CTE) → 계정과 묶기"로 바꿔 1.5ms. QRY-33(태그별)도 같은 이유로 60ms → 3ms.

**검토했지만 만들지 않은 인덱스**

- IDX-03(결번) `journal_line (ledger_id, account_id)`: RLS용으로 검토했습니다. 정책은 전표에서 좁힌 뒤 라인에 적용되므로 플래너가 쓰지 않았습니다.
- `pg_trgm` GIN(가맹점·메모): 가계부·기간으로 먼저 좁히면 IDX-01만으로 1ms 미만입니다.
- `journal_entry (created_by)`: 사용자 삭제 기능이 없어 FK 검사용 인덱스가 필요 없습니다.

### 4.5 실행 환경과 초기화 절차

- PostgreSQL 버전: **16** (로컬 검증 16.15). `UNIQUE NULLS NOT DISTINCT` 때문에 15 이상, `gen_random_uuid()` 때문에 13 이상이 필요하다.
- 응용 프로그램: Python 3.12, 패키지 관리는 **uv**(`pyproject.toml` + `uv.lock`, `requirements.txt` 없음). 설치는 `uv sync`다.
  - 패키지: fastapi, uvicorn[standard], jinja2, itsdangerous, psycopg[binary,pool], argon2-cffi / 개발: pytest, httpx2
  - 검증한 버전: FastAPI 0.168, Starlette 1.10, psycopg 3.3, PostgreSQL 16.15
- 가장 쉬운 실행: **Docker Compose** — `cp .env.example .env` → `docker compose up -d` (db: postgres:16 + app: FastAPI). 빈 볼륨이면 `docker/db/10-init.sh`가 `migrations/`를 번호 순서로 적용한다.
- 환경변수 (`.env.example` 제공, `.env`는 git 제외)

  ```bash
  export MOA_APP_URL="postgresql://moa_app:${MOA_APP_PW}@localhost:5432/moa"
  export MOA_BATCH_URL="postgresql://moa_batch:${MOA_BATCH_PW}@localhost:5432/moa"
  export MOA_AUDIT_URL="postgresql://moa_audit:${MOA_AUDIT_PW}@localhost:5432/moa"
  export MOA_SECRET_KEY="(32바이트 이상 난수)"   # 세션 쿠키 서명. 바꾸면 기존 로그인이 모두 풀림
  export MOA_ENV=dev                            # dev: /docs 켬, https_only 끔 / prod: 반대
  # 테스트 전용: MOA_TEST_MODE=1 → X-Moa-Fault(after_lines|unbalanced|after_reverse), X-Moa-Pause(<단계>:<초>) 헤더 허용
  ```

- Docker 없이 직접 만들 때
  - 계정·DB 생성 (superuser로 1회): `psql -d postgres -v owner_pw=… -v app_pw=… -v batch_pw=… -v audit_pw=… -f migrations/0001_roles.sql`
  - 스키마: `psql -U moa_owner -d moa -v ON_ERROR_STOP=1 -f migrations/0002_schema.sql` — 테이블 10, 트리거 8, RLS 정책 25, 보안 함수 5, GRANT
  - 초기 데이터: `psql -U moa_owner -d moa -v ON_ERROR_STOP=1 -f migrations/0003_seed.sql` — 사용자 5, 가계부 2, 계정 36, 전표 2,680 / 라인 5,360. **시드 사용자 비밀번호는 모두 `moa1234!`**(argon2id 해시)
  - 플래너 설정: `psql -U moa_owner -d moa -f migrations/0004_tuning.sql` (`random_page_cost = 1.1`)
- 성능 비교용(선택): `psql -U moa_owner -d moa -v ON_ERROR_STOP=1 -f migrations/perf/seed_perf.sql` (전표 약 21.3만 추가, 로컬 약 3분)
- 웹 서버 실행
  - 개발: `uv run uvicorn src.main:app --reload --port 8000`
    - 브라우저: http://localhost:8000 → `/signin`에서 `jimin@example.com` / `moa1234!`
    - API 문서: http://localhost:8000/docs (Swagger UI. 로그인 API를 먼저 호출하면 쿠키가 붙어 다른 API를 바로 시험할 수 있음)
  - 운영 예: `uv run uvicorn src.main:app --host 0.0.0.0 --port 8000 --workers 2` (앞단 리버스 프록시에서 HTTPS 처리)
- 정기 거래 cron: `10 0 * * * cd /srv/moa && uv run python -m src.jobs.recurring >> logs/recurring.log 2>&1`. 관리자 화면의 [지금 실행]도 같은 함수를 호출한다.
- 테스트
  - API 테스트: `uv run pytest` (72개). 테스트 전용 DB `moa_test`(`docker/db/20-test-db.sh`)를 세션마다 시드로 되돌린다.
  - 동시성 시연: 서버를 `MOA_TEST_MODE=1 uv run uvicorn src.main:app`으로 띄운 뒤 `uv run python tests/run_concurrent.py {cash|strict|amend [id]|double-submit|copy|recurring|cross-transfer|all}`. 매번 새 가계부를 만들어 하므로 몇 번이든 다시 실행할 수 있다.
  - 시연 리허설: 시드 직후 DB에서 `uv run python -m tests.demo_run` (SC-01 → SC-12를 HTTP로 실행하고 실제 값을 기록)
  - 권한·제약(앱 우회): `psql -U moa_app -d moa -f tests/sql/violations_ledger.sql`, `tests/sql/violations_budget.sql`
  - 실행 계획: `uv run python -m tests.explain_compare [--ledger 1] [--markdown]`
- 세션 상태 확인(`pg_stat_activity`)은 다른 계정의 쿼리가 가려지므로 superuser나 `pg_monitor` 권한이 있는 계정으로 한다.
- 처음부터 다시: `docker compose down -v && docker compose up -d` (또는 `DROP DATABASE moa;` 뒤 위 절차). 시나리오 예시의 ID·금액은 이 절차 직후 SC-02 → SC-12 순서로 실행했을 때 기준이다. SC-01의 HTTP 흐름은 새 사용자로 따로 실행했다.

---

## 5. 역할 분담

1인 프로젝트이므로 모든 업무를 윤영채가 맡습니다.

| 팀원 | 담당 |
|---|---|
| 윤영채 (2019112149) | 전체: 요구 분석·업무 규칙, ERD·`schema.sql`(원장 트리거·RLS)·정규화 근거, 서비스 계층 FEAT-01~12(FUNC-01~35, 38), FastAPI 앱·JSON API·Web UI(FEAT-13, FUNC-36~37), 시드 데이터, 테스트 TEST-01~30, 검증 보고서·발표 |

| 주차 | 목표 | 산출물 |
|---|---|---|
| 1주 | 주제·업무 규칙·복식부기 범위 확정 | 제안서, BR-01~12 |
| 2주 | ERD, 관계 스키마, 원장 트리거·RLS 초안, 대표 SQL | `moa_erd.pdf`, `schema.sql`, 명세서 초안 |
| 3주 | FastAPI 골격(세션 쿠키·오류 변환·트랜잭션 헬퍼), 인증·가계부·계정과목·전표 기록·이체 API와 로그인·홈·전표 입력 화면 (FEAT-01~05, 13) | 브라우저에서 SC-01~03 동작 |
| 4주 | 정정·검색·예산·보고서 API와 화면 (FEAT-06~10), **중간 시연(브라우저)** | SC-04~05 동작 |
| 5주 | 동시성·롤백·RLS·제약 검증(HTTP 동시 요청 스크립트 포함), 인덱스·RLS 성능 비교 (TEST-06~26, 29~30) | 검증 보고서 초안 |
| 6주 | 정기 거래 배치·관리자 화면(FEAT-11~12), 실행 안내, **최종 시연** | SC-06~12, README |

시간이 부족하면 우선순위가 "선택"인 REQ-12(정기 거래)와 REQ-13(관리자 기능)부터 뺍니다. 단, 잔액 대조 쿼리(REQ-19)는 필수이므로 관리자 화면 없이 `GET /api/admin/integrity` API만이라도 남깁니다. 화면은 홈·전표 입력·거래 검색·예산을 먼저 만들고, 보고서 차트와 설정 화면은 뒤로 미룹니다.

## 6. 기타 메모

**용어**

| 용어 | 뜻 |
|---|---|
| 전표 (journal_entry) | 거래 1건. 날짜·유형·가맹점·작성자 |
| 분개 라인 (journal_line) | 전표의 한 줄. 계정 1개 + 차변 또는 대변 금액 |
| 차변 / 대변 | 왼쪽 / 오른쪽. 자산·비용은 차변이 증가, 부채·자본·수익은 대변이 증가(`account.normal_side`) |
| 지갑 | 잔액을 가진 자산(현금·은행·저축)과 부채(카드) 계정 |
| 기초 순자산 | 가계부를 시작할 때 이미 있던 돈의 상대 계정(자본). OPENING 전표에서만 사용 |
| 역분개 | 원 전표의 차변·대변을 정확히 뒤집은 취소 전표 |
| 시산표 | 계정 유형별 차변·대변 합계표. 합계의 차이는 항상 0 |
| 엄격 예산 / 알림 비율 | 초과 지출을 거부하는 예산 / 집행률이 이 값 이상이면 WARN(기본 0.80) |

**함수 이름 규칙** (명세서 Function 시트 FUNC-01 ~ 38)

- 서비스 함수는 snake_case `동사_대상`으로 짓습니다. 목록을 돌려주면 대상을 복수형으로 씁니다(`list_wallets`, `copy_budgets`).
- 인증 함수는 API 경로와 같은 이름을 씁니다(`signup`, `signin`, `signout`).
- FastAPI 의존성과 컨텍스트 관리자는 관례대로 명사입니다(`current_user`, `transaction`).

| 동사 | 뜻 | 예 |
|---|---|---|
| `create_` | 행 생성 (POST) | `create_ledger`, `create_wallet`, `create_category`, `create_entry`, `create_recurring_rule` |
| `get_` | 하나 또는 계산 결과 조회 | `get_entry`, `get_member_role`, `get_budget_status`, `get_report`, `get_pnl_trend` |
| `list_` / `search_` | 목록 / 조건 검색 목록 | `list_ledgers`, `list_categories` / `search_entries` |
| `update_` / `set_` | 일부 수정 / 있으면 수정·없으면 생성 (PUT) | `update_member_role` / `set_budget` |
| `add_` / `remove_` | 관계 행 연결·해제 | `add_member`, `remove_member`, `add_tags` |
| `deactivate_` · `cancel_` · `amend_` | 삭제 대신 쓰는 업무 동작 | `deactivate_account`, `cancel_entry`(역분개), `amend_entry`(역분개 + 새 전표) |
| `copy_` · `run_` · `check_` | 복사 / 배치 실행 / 점검 | `copy_budgets`, `run_recurring_rules`, `check_ledger_integrity` |
| `build_` · `prepare_` · `translate_` | DB를 쓰지 않거나 호출자 트랜잭션 안에서 쓰는 보조 함수 | `build_lines`, `prepare_lines`, `translate_error` |

매개변수 이름도 맞췄습니다.

- 요청한 사용자: `user_id`
- 대상 구성원: `member_user_id`
- 계정: `account_id`
- 기간: `from_*` / `to_*`

**제출 전 확인 목록**

- [x] ERD(`moa_erd.pdf`)의 테이블·컬럼 이름이 4.2 표, 명세서 Query 시트 "사용 테이블"과 같은가 — 구현 DB(`0002_schema.sql`)의 테이블 10개·컬럼과 대조함 (2026-12-16)
- [x] 시연 환경에서 다시 실행한 결과로 전표 번호를 확인했는가 — 시연 리허설(`tests/demo_run.py`) 결과는 시연 시나리오 문서에 기록. 이 문서의 예시 값은 설계 단계 값으로 둠(3장 첫머리 참고)
- [x] TEST 시트 "실제 결과"와 "통과 여부"를 채웠는가 — 30개 모두 통과 (2026-12-16)
- [ ] 시연 서버가 `MOA_ENV=prod`(또는 `/docs` 꺼짐)이고 `MOA_TEST_MODE`가 꺼져 있는가. 장애 주입 시연(SC-09)은 테스트 모드 서버를 따로 띄워서 하는가 — 시연 당일 확인

**구현하면서 이 문서와 달라진 점** (2026-12-16, 자세한 이유는 `docs/plan/` 단계별 문서)

- 폴더·실행 명령: `moa/` → `src/`, `schema.sql` 등 → `migrations/000N_*.sql`, `pip`·`requirements.txt` → `uv`·`pyproject.toml`, Docker Compose 추가 (ADR 2026-12-16-02)
- 동시성 도구는 시나리오마다 새 가계부를 만들어 실행하므로 `tests/fixtures/sc07.sql` 같은 준비 SQL이 필요 없다. 금액은 SC-07·08 예시와 같게 맞췄다.
- 실행기 응답에 실패 목록 `failures`를 더했다. 정기 거래 목록·중지 API를 더했다(설정 화면용).
- 설정 화면은 구성원 누구나 읽기 전용으로 볼 수 있다(변경은 OWNER). 예산 인라인 편집은 [금액 수정] 버튼으로 했다.
- 성능: `0004_tuning.sql`(random_page_cost 1.1), QRY-31·33을 "가계부·기간으로 먼저 좁히기"로 바꿈(4.4절). 실서버 동시 요청 80건에서 연결 풀 대기로 503이 나던 문제를 고침(연결 차례를 이벤트 루프에서 기다림).

**알려진 제약 / 다음 버전**

- 세션은 서버에 상태가 없는 서명 쿠키라서, 로그아웃 전에 복사된 쿠키는 만료(7일)까지 유효합니다(TEST-30). 서버 측 세션 테이블로 바꾸는 방안은 4.1절에 적었습니다.
- `app.user_id`는 응용 서버가 로그인 확인 후 설정합니다. RLS는 앱 코드의 권한 누락·잘못된 ID 지정을 막지만, 응용 서버 자체가 탈취되면 막지 못합니다.
- 전표 날짜를 과거로 수정해도 역분개는 원 전표 날짜로 기록되므로, 이미 마감한 달이라는 개념은 없습니다(결산 범위 제외).
- 구성원 간 정산은 구성원별 미수금·미지급금(자산·부채) 계정을 추가하는 방식으로 같은 원장 구조 안에서 확장할 수 있습니다.
