"""앱 예외와 DB 오류 → 앱 예외 변환.

FUNC-03 transaction()이 psycopg 오류를 `from_db_error()`로 앱 예외로 바꿔 다시 던지고,
FUNC-37 translate_error()(main.py)가 앱 예외를 HTTP 응답 {error, message, detail}로 만든다.
변환표: docs/moa_user-scenario.md 4.1, 제약 이름 규칙: ADR 2026-12-16-03.
"""

from __future__ import annotations

from typing import Any

import psycopg
from psycopg import errors as pg


class AppError(Exception):
    status: int = 500
    code: str = "INTERNAL_ERROR"
    message: str = "서버 오류가 발생했습니다"

    def __init__(self, message: str | None = None, *, detail: Any = None,
                 headers: dict[str, str] | None = None, constraint: str | None = None):
        super().__init__(message or self.message)
        self.message = message or self.message
        self.detail = detail
        self.headers = headers or {}
        self.constraint = constraint


# --- 401 -------------------------------------------------------------------
class NotAuthenticated(AppError):
    status, code, message = 401, "NOT_AUTHENTICATED", "로그인이 필요합니다"


class AuthFailed(AppError):
    status, code, message = 401, "SIGNIN_FAILED", "이메일 또는 비밀번호가 틀립니다"


# --- 403 -------------------------------------------------------------------
class NotAMember(AppError):
    status, code, message = 403, "NOT_A_MEMBER", "이 가계부의 구성원이 아닙니다"


class PermissionDenied(AppError):
    status, code, message = 403, "FORBIDDEN", "권한이 없습니다"


class AdminOnly(AppError):
    status, code, message = 403, "FORBIDDEN", "관리자만 사용할 수 있습니다"


# --- 404 -------------------------------------------------------------------
class NotFound(AppError):
    status, code, message = 404, "NOT_FOUND", "찾을 수 없습니다"


class UserNotFound(AppError):
    status, code, message = 404, "USER_NOT_FOUND", "가입되지 않은 이메일입니다"


# --- 409 -------------------------------------------------------------------
class EmailAlreadyExists(AppError):
    status, code, message = 409, "EMAIL_TAKEN", "이미 가입된 이메일입니다"


class InsufficientBalance(AppError):
    status, code, message = 409, "INSUFFICIENT_BALANCE", "잔액이 부족합니다"


class BudgetExceeded(AppError):
    status, code, message = 409, "BUDGET_EXCEEDED", "엄격 예산을 넘습니다"


class AlreadyAmended(AppError):
    status, code, message = 409, "ALREADY_AMENDED", "다른 구성원이 먼저 수정·취소했습니다. 최신 내용을 확인하세요"


class NotEditable(AppError):
    status, code, message = 409, "NOT_EDITABLE", "이미 취소되었거나 정정할 수 없는 전표입니다"


class Duplicate(AppError):
    status, code, message = 409, "DUPLICATE", "이미 있는 항목입니다"


class AlreadyMember(AppError):
    status, code, message = 409, "ALREADY_MEMBER", "이미 이 가계부의 구성원입니다"


# --- 422 -------------------------------------------------------------------
class ValidationFailed(AppError):
    status, code, message = 422, "VALIDATION_ERROR", "입력값을 확인하세요"


class Unbalanced(AppError):
    status, code, message = 422, "UNBALANCED_ENTRY", "차변 합계와 대변 합계가 다릅니다"


class InvalidEntry(AppError):
    status, code, message = 422, "INVALID_ENTRY", "전표 형식이 올바르지 않습니다"


class InvalidTag(AppError):
    status, code, message = 422, "INVALID_TAG", "태그 이름에는 공백, #, 쉼표를 쓸 수 없습니다"


class InvalidAccount(AppError):
    status, code, message = 422, "INVALID_ACCOUNT", "사용할 수 없는 계정이 있습니다"


# --- 500 / 503 -------------------------------------------------------------
class FaultInjected(AppError):
    """테스트 모드 장애 주입 (X-Moa-Fault: after_lines 등)."""
    status, code = 500, "FAULT_INJECTED"


class IsolationGuard(AppError):
    status, code, message = 500, "ISOLATION_GUARD", "서버 설정 오류: 지출 기록의 격리 수준이 올바르지 않습니다"


class Busy(AppError):
    status, code, message = 503, "BUSY", "다른 요청을 처리 중입니다. 잠시 후 다시 시도하세요"

    def __init__(self, message: str | None = None, **kw: Any):
        kw.setdefault("headers", {"Retry-After": "1"})
        super().__init__(message, **kw)


class DbUnavailable(Busy):
    code, message = "DB_UNAVAILABLE", "DB 연결이 끊겨 저장하지 않았습니다. 잠시 후 다시 시도하세요"


class ReportTimeout(Busy):
    code, message = "TIMEOUT", "조회 시간이 5초를 넘었습니다. 기간을 줄여 다시 시도하세요"


# 트리거가 한국어 문구를 담아 던지는 제약 이름 (ADR 2026-12-16-03). 메시지를 그대로 쓴다
_TRIGGER_MESSAGES = {
    "ck_account_balance", "strict_budget", "entry_balanced", "entry_shape", "reversal_mirror",
    "account_depth", "account_scope", "account_immutable", "budget_top_level", "budget_scope",
    "line_account_scope", "line_account_active", "line_equity",
}

# 제약 이름 → (앱 예외, 고정 문구). 문구가 None이면 예외 클래스 기본 문구(트리거 제약은 DB 문구)
_BY_CONSTRAINT: dict[str, tuple[type[AppError], str | None]] = {
    "ck_account_balance": (InsufficientBalance, None),
    "strict_budget": (BudgetExceeded, None),
    "entry_balanced": (Unbalanced, None),
    "entry_shape": (InvalidEntry, None),
    "reversal_mirror": (InvalidEntry, None),
    "ck_tag_name": (InvalidTag, None),
    "uq_entry_reverses": (AlreadyAmended, None),
    "uq_user_email_lower": (EmailAlreadyExists, None),
    "ledger_member_pkey": (AlreadyMember, None),
    "uq_account_name": (Duplicate, "같은 이름의 계정이 이미 있습니다"),
    "uq_tag_name": (Duplicate, "같은 이름의 태그가 이미 있습니다"),
    "fk_account_parent": (ValidationFailed, "상위 계정이 없거나 유형이 다릅니다"),
    "fk_budget_account": (ValidationFailed, "예산은 비용 계정에만 설정할 수 있습니다"),
    "ck_ledger_name": (ValidationFailed, "이름을 입력하세요"),
    "ck_account_name": (ValidationFailed, "이름을 입력하세요"),
}


def from_db_error(e: psycopg.Error) -> AppError:
    """psycopg 오류 → 앱 예외 (SQLSTATE + 제약 이름)."""
    diag = e.diag
    constraint = diag.constraint_name
    db_msg = diag.message_primary or str(e)
    detail = {"db": db_msg}

    if isinstance(e, pg.InsufficientPrivilege):                        # 42501
        return PermissionDenied(detail=detail)
    if isinstance(e, pg.LockNotAvailable):                              # 55P03 lock_timeout
        return Busy(detail=detail)
    if isinstance(e, (pg.SerializationFailure, pg.DeadlockDetected)):   # 40001, 40P01
        return Busy(detail=detail)
    if isinstance(e, pg.QueryCanceled):                                 # 57014 statement_timeout
        return ReportTimeout(detail=detail)
    if isinstance(e, pg.ObjectNotInPrerequisiteState) and constraint == "isolation_guard":  # 55000
        return IsolationGuard(db_msg, detail=detail, constraint=constraint)
    if isinstance(e, (pg.UniqueViolation, pg.CheckViolation, pg.ForeignKeyViolation,
                      pg.NotNullViolation, pg.RestrictViolation)):
        cls, fixed = _BY_CONSTRAINT.get(constraint or "", (None, None))
        message = db_msg if constraint in _TRIGGER_MESSAGES else fixed
        if cls is not None:
            return cls(message, detail=detail, constraint=constraint)
        if isinstance(e, pg.UniqueViolation):
            return Duplicate(detail=detail, constraint=constraint)
        if isinstance(e, pg.RestrictViolation):                          # append-only
            return PermissionDenied(db_msg, detail=detail, constraint=constraint)
        return ValidationFailed(message, detail=detail, constraint=constraint)
    if isinstance(e, (psycopg.OperationalError, pg.AdminShutdown)):      # 연결 끊김
        return DbUnavailable(detail=detail)
    return AppError(detail=detail)
