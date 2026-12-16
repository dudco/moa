# docs

설계 문서 정본: `moa_spec.xlsx`(명세서), `moa_user-scenario.md`(사용자 시나리오), `moa_erd.pdf`(ERD).
최종 발표 자료: `moa_presentation.pptx` (15~22번 슬라이드에 시연 영상 포함).
시연 녹화 원본: `demo/` (시나리오 단계별 클립 8개 + 전체 `moa-demo-full.mp4`, 시드 직후 서버에서 녹화).

| 폴더 | 내용 |
|---|---|
| `spec/` | 구현 스펙. 무엇을 만드는가 |
| `plan/` | 실행 계획. 어떤 순서로 만드는가 (단계별 세부 계획 포함) |
| `adr/` | 설계 결정 기록(Architecture Decision Record). 왜 그렇게 정했는가 |

## 파일 이름 규칙

`YYYY-MM-DD-NN-제목.md` — 작성일 + 그날의 일련번호(01부터) + 영문 kebab-case 제목.

- 예: `plan/2026-12-16-01-roadmap.md`, `plan/2026-12-17-01-stage1-db-schema.md`
- 문서는 덮어쓰기보다 새 번호로 추가한다. 이전 문서를 대체하면 새 문서 머리에 `대체: <이전 파일>`을, 이전 문서 머리에 `대체됨: <새 파일>`을 적는다.
- 단계(plan 0~7단계)를 시작할 때 그 단계의 세부 계획을 `plan/`에 새 파일로 만들고, 끝나면 로드맵의 진행 기록에 한 줄 남긴다.

## 현재 문서

- 스펙: [spec/2026-12-16-01-implementation-spec.md](spec/2026-12-16-01-implementation-spec.md)
- 로드맵: [plan/2026-12-16-01-roadmap.md](plan/2026-12-16-01-roadmap.md)
  - 1단계 DB 스키마: [plan/2026-12-16-02-stage1-db-schema.md](plan/2026-12-16-02-stage1-db-schema.md)
  - 2단계 백엔드 골격: [plan/2026-12-16-03-stage2-backend-skeleton.md](plan/2026-12-16-03-stage2-backend-skeleton.md)
  - 3단계 가계부·계정·전표 기록: [plan/2026-12-16-04-stage3-ledger-entry-api.md](plan/2026-12-16-04-stage3-ledger-entry-api.md)
  - 4단계 정정·검색·예산·보고서: [plan/2026-12-16-05-stage4-amend-search-budget-report.md](plan/2026-12-16-05-stage4-amend-search-budget-report.md)
  - 5단계 정기 거래·관리자: [plan/2026-12-16-06-stage5-recurring-admin.md](plan/2026-12-16-06-stage5-recurring-admin.md)
  - 6단계 화면: [plan/2026-12-16-07-stage6-screens.md](plan/2026-12-16-07-stage6-screens.md)
  - 7단계 검증·성능·제출: [plan/2026-12-16-08-stage7-verify-perf-submit.md](plan/2026-12-16-08-stage7-verify-perf-submit.md)
  - 최종 시연 대본: [plan/2026-12-16-09-demo-scenario.md](plan/2026-12-16-09-demo-scenario.md) (리허설 로그: [plan/2026-12-16-09-demo-rehearsal-log.md](plan/2026-12-16-09-demo-rehearsal-log.md))
- ADR
  - [adr/2026-12-16-01-frontend-stack.md](adr/2026-12-16-01-frontend-stack.md) — 프론트엔드 FastAPI + Jinja2 (채택)
  - [adr/2026-12-16-02-project-layout-uv.md](adr/2026-12-16-02-project-layout-uv.md) — migrations/·src/ 구조, uv (채택)
  - [adr/2026-12-16-03-isolation-guard-sqlstate.md](adr/2026-12-16-03-isolation-guard-sqlstate.md) — 트리거 오류 코드 규칙 (채택)
  - [adr/2026-12-16-04-single-db-account.md](adr/2026-12-16-04-single-db-account.md) — 서버 배포는 DB 계정 하나 방식 (채택)
- 서버 배포 (서버 PostgreSQL, 포트 62149): [plan/2026-12-16-10-server-deploy.md](plan/2026-12-16-10-server-deploy.md)
