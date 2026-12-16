# 6단계 세부 계획·결과: 화면 (FEAT-13)

- 로드맵: [2026-12-16-01-roadmap.md](2026-12-16-01-roadmap.md) 6단계
- 상태: **완료** (2026-12-16)
- 방식: FastAPI + Jinja2 + fetch (ADR 2026-12-16-01). 페이지 라우트는 HTML 틀만 돌려주고, 데이터는 화면이 JSON API로 불러온다(시나리오 4.1 "화면 목록").

## 산출물

| 파일 | 내용 |
|---|---|
| `src/pages.py` | 페이지 라우트 12개, 로그인 확인(없으면 303 `/signin?next=`), 가계부 역할 확인(`get_member_role`), 오류 화면 |
| `src/main.py` | 페이지 라우터·`/static` 등록, 페이지용 예외 처리기 |
| `src/templates/*.html` | base, error, signin, signup, index(내 가계부), ledger_home, entries, entry_detail, budgets, report, settings, admin |
| `src/static/app.js` | 공통 모듈 `MOA`: fetch 래퍼(401이면 로그인으로), 오류 표시, 토스트, 계정 트리 캐시, 전표 입력 창(유형 탭·분할·태그·`Idempotency-Key`) |
| `src/static/app.css` | 공통 스타일 |
| `src/static/vendor/chart.umd.min.js` | Chart.js 4.6.3 (MIT, 라이선스 `chart.js-LICENSE.md`). CDN 없이 저장소에 포함 |
| `src/services/budget.py`, `src/api/budgets.py` | 예산 현황에 `alert_ratio` 추가(예산 수정 창이 경고 비율을 유지하도록) |
| `tests/test_pages.py` | pytest 13개 (전체 72개) |

## 화면별 동작

| 화면 | 동작 |
|---|---|
| `/signin`, `/signup` | 가입하면 바로 로그인. `next`는 `/`로 시작하는 내부 경로만 받는다(`//` 거부) |
| `/` 내 가계부 | 가계부 카드, [새 가계부] → 만든 뒤 설정 화면으로 |
| `/ledgers/{id}` 홈 | 이번 달 예산 막대, 지갑·순자산(카드는 부채), 최근 전표 10개, [+ 지출] [+ 수입] [이체] (EDITOR 이상) |
| 전표 입력 창 | 유형 탭, 분할 줄 추가, 태그 칩(Enter). 창을 열 때 만든 `Idempotency-Key`로 저장 → 두 번 눌러도 전표 1개. 저장 후 토스트에 잔액·예산 경고. `INVALID_TAG`이면 해당 칩을 빨갛게 |
| `/ledgers/{id}/entries` 거래 | 필터 바 ↔ 주소 쿼리 문자열 동기화(뒤로 가기·공유 가능), 합계 줄, 페이지 |
| `/ledgers/{id}/entries/{eid}` 상세 | 분개 표, "수정됨 → #새 전표 (역분개 #)" / "취소됨" 안내, 수정 전 전표 링크. [수정]은 기존 값이 채워진 입력 창 → 저장하면 새 전표로 이동. [취소]는 확인 후 실행 |
| `/ledgers/{id}/budgets/{yyyy-mm}` 예산 | 이전·다음 달, 막대(WARN 노랑·OVER 빨강·엄격 🔒). OWNER만 [지난달에서 복사]·[예산 추가]·[금액 수정] |
| `/ledgers/{id}/report?month=` 보고서 | 손익 꺾은선+순이익 막대+월 예산 점선, 비용 도넛, 대분류 순위·전월 대비, 구성원 가로 막대, 태그 표, 재무상태 표 |
| `/ledgers/{id}/settings` 설정 | [지갑] [계정과목] [구성원] [정기 거래] 탭. 입력 폼과 변경 버튼은 OWNER만 |
| `/admin` 관리자 | [시스템 계정] [정기 거래 지금 실행] [정합성 점검]. DB의 `is_admin()`이 아니면 403 화면 |

## 결정 사항

- 화면의 버튼 숨김은 편의일 뿐이다. 권한은 API·DB가 판정한다(SC-11). 비구성원이 가계부 화면을 열면 403/404 오류 화면.
- 차트 라이브러리는 Chart.js를 `src/static/vendor/`에 넣어 오프라인에서도 동작하게 했다.
- 전표 상세 화면은 창이 다시 포커스될 때 새로 불러온다(다른 사람이 수정·취소한 경우 반영).

## 확인

- `uv run pytest -q` → 72 passed (화면 13개 포함).
- 헤드리스 Chrome(playwright)으로 시드 DB에서 재생: 지민 로그인 → 홈 → 지출 입력(태그 포함) → 거래 검색 → 상세 → 수정(새 전표로 이동, 원 전표에 "수정됨") → 새 전표 취소 → 예산 → 보고서(차트 3개) → 설정 탭 4개, 관리자: 정기 거래 실행(1건 생성)·정합성 점검(불일치 0), 하늘(VIEWER): 입력 버튼 없음·설정 읽기 전용·`/admin` 403. 콘솔 오류 없음.

## 시나리오와 다른 점 (7단계에서 문서 맞춤)

- 설정 화면은 시나리오에 "OWNER"로 되어 있지만, 구성원 누구나 읽기 전용으로 볼 수 있게 했다(변경 폼은 OWNER만).
- 예산 "인라인 편집"은 [금액 수정] 버튼 → 입력 상자로 구현했다.
- 정기 거래 목록·중지 버튼은 5단계에서 추가한 API를 쓴다(명세에는 등록만 있음).
