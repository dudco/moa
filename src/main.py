"""MOA FastAPI 앱: 세션 미들웨어, JSON 전용 요청, 오류 변환(FUNC-37), 라우터."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware

from . import db, pages
from .api import accounts, admin, auth, budgets, entries, ledgers
from .config import get_settings
from .errors import AppError, ValidationFailed

SESSION_MAX_AGE = 7 * 24 * 60 * 60  # 7일
log = logging.getLogger("moa")


@asynccontextmanager
async def lifespan(_: FastAPI):
    db.open_pools()
    yield
    db.close_pools()


def create_app() -> FastAPI:
    s = get_settings()
    app = FastAPI(
        title="MOA", version="0.1.0", lifespan=lifespan,
        docs_url="/docs" if s.is_dev else None,
        redoc_url=None,
        openapi_url="/openapi.json" if s.is_dev else None,
    )
    app.add_middleware(
        SessionMiddleware, secret_key=s.secret_key, session_cookie="moa_session",
        max_age=SESSION_MAX_AGE, same_site="lax", https_only=s.cookie_secure,
    )

    @app.middleware("http")
    async def json_only(request: Request, call_next):
        """CSRF 대책: 상태를 바꾸는 /api 요청은 JSON 본문만 받는다 (일반 HTML 폼 차단)."""
        if (request.method in ("POST", "PUT", "PATCH", "DELETE")
                and request.url.path.startswith("/api/")
                and int(request.headers.get("content-length") or 0) > 0
                and not request.headers.get("content-type", "").startswith("application/json")):
            return error_response(415, "UNSUPPORTED_MEDIA_TYPE", "JSON 본문(application/json)만 받습니다")
        return await call_next(request)

    app.add_exception_handler(pages.LoginRequired, pages.login_redirect)
    app.add_exception_handler(pages.PageError, pages.page_error)
    app.add_exception_handler(AppError, translate_error)
    app.add_exception_handler(RequestValidationError, translate_error)
    app.add_exception_handler(Exception, translate_error)

    app.include_router(auth.router)
    app.include_router(ledgers.router)
    app.include_router(accounts.router)
    app.include_router(entries.router)
    app.include_router(budgets.router)
    app.include_router(admin.ledger_router)
    app.include_router(admin.router)
    app.include_router(pages.router)
    app.mount("/static", StaticFiles(directory=pages.BASE / "static"), name="static")

    @app.get("/healthz", include_in_schema=False)
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    return app


def error_response(status: int, code: str, message: str, detail=None,
                   headers: dict[str, str] | None = None) -> JSONResponse:
    return JSONResponse({"error": code, "message": message, "detail": detail},
                        status_code=status, headers=headers)


def translate_error(request: Request, exc: Exception) -> JSONResponse:
    """FUNC-37: 앱 예외·Pydantic 검증 오류를 {error, message, detail} + HTTP 상태로.

    DB 오류는 FUNC-03 transaction()이 이미 앱 예외로 바꿔 둔다(errors.from_db_error).
    """
    if isinstance(exc, RequestValidationError):
        exc = ValidationFailed(detail=[
            {"field": ".".join(str(p) for p in err["loc"] if p not in ("body", "query", "path")) or None,
             "message": err["msg"]}
            for err in exc.errors()
        ])
    if not isinstance(exc, AppError):
        log.exception("처리하지 못한 예외: %s %s", request.method, request.url.path, exc_info=exc)
        exc = AppError()  # 처리하지 못한 예외는 내부 정보 없이 500
    return error_response(exc.status, exc.code, exc.message, exc.detail, exc.headers)


app = create_app()
