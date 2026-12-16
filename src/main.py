"""MOA FastAPI 앱 진입점.

2단계(백엔드 골격)에서 세션 미들웨어, 오류 변환(FUNC-37), 라우터를 붙인다.
지금은 docker compose 확인용 헬스 체크만 있다.
"""

from fastapi import FastAPI

app = FastAPI(title="MOA", version="0.1.0")


@app.get("/healthz", include_in_schema=False)
def healthz() -> dict[str, str]:
    return {"status": "ok"}
