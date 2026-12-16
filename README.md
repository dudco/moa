# MOA

복식부기 원장 기반 공유 가계부·예산 관리 시스템 (데이터베이스체제 텀프로젝트).

- 설계 문서: [docs/](docs/) — 명세서 `moa_spec.xlsx`, 시나리오 `moa_user-scenario.md`, ERD `moa_erd.pdf`
- 구현 스펙·로드맵·결정 기록: [docs/README.md](docs/README.md)

## 개발 환경

```bash
uv sync                                       # 의존성 설치 (Python 3.12, .venv 생성)
uv run uvicorn src.main:app --reload --port 8000
uv run pytest
```

DB 초기화 절차는 1단계 완료 후 추가합니다.
