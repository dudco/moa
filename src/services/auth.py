"""인증 서비스 (FUNC-01 signup, FUNC-02 signin, FUNC-04 get_member_role, FUNC-38 signout).

함수는 FUNC-03 transaction()이 돌려준 커서를 받는다(명세서 원형의 conn/cur).
"""

from __future__ import annotations

from dataclasses import dataclass

import psycopg
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from starlette.requests import Request

from ..errors import AuthFailed, ValidationFailed

_ph = PasswordHasher()  # argon2id 기본값
# 없는 이메일도 같은 시간만큼 검증해서 응답 시간으로 가입 여부가 드러나지 않게 한다
_DUMMY_HASH = _ph.hash("moa-dummy-password")

MIN_PASSWORD = 8


@dataclass(frozen=True)
class User:
    user_id: int
    display_name: str
    system_role: str


def signup(cur: psycopg.Cursor, email: str, password: str, display_name: str) -> int:
    """FUNC-01: 비밀번호 규칙 확인 → argon2id 해시 → app_user INSERT (QRY-01). 23505 → EmailAlreadyExists."""
    if len(password) < MIN_PASSWORD:
        raise ValidationFailed(detail=[{"field": "password", "message": f"비밀번호는 {MIN_PASSWORD}자 이상이어야 합니다"}])
    row = cur.execute(
        "INSERT INTO app_user (email, password_hash, display_name)\n"
        "VALUES ($1, $2, $3)\n"
        "RETURNING user_id;",
        [email.strip(), _ph.hash(password), display_name.strip()],
    ).fetchone()
    return row["user_id"]


def signin(cur: psycopg.Cursor, email: str, password: str) -> User:
    """FUNC-02: auth_password_hash()로 해시를 받아 argon2 검증 (QRY-02). 실패는 구분 없이 AuthFailed."""
    row = cur.execute(
        "SELECT user_id, password_hash, display_name, system_role\n"
        "FROM auth_password_hash($1);",
        [email.strip()],
    ).fetchone()
    try:
        _ph.verify(row["password_hash"] if row else _DUMMY_HASH, password)
    except (VerificationError, InvalidHashError):
        raise AuthFailed() from None
    if row is None:
        raise AuthFailed()
    return User(row["user_id"], row["display_name"], row["system_role"])


def get_member_role(cur: psycopg.Cursor, ledger_id: int) -> str | None:
    """FUNC-04: 세션 사용자의 가계부 역할 (QRY-04). 구성원이 아니면 None. 권한 판정 자체는 RLS가 한다."""
    row = cur.execute(
        "SELECT role\n"
        "FROM ledger_member\n"
        "WHERE ledger_id = $1 AND user_id = app_uid();",
        [ledger_id],
    ).fetchone()
    return row["role"] if row else None


def signout(request: Request) -> None:
    """FUNC-38: 세션 쿠키 내용을 비운다. 상태 없는 서명 쿠키라 이전에 복사한 쿠키는 만료까지 유효(TEST-30)."""
    request.session.clear()
