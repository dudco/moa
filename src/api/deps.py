"""FastAPI 의존성: 요청당 DB 연결, 세션 사용자(FUNC-36), 가계부 구성원 확인(FUNC-04)."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from typing import Annotated

import psycopg
from fastapi import Depends, Path, Request

from .. import db
from ..errors import NotAMember, NotAuthenticated
from ..services.auth import get_member_role

SESSION_KEYS = ("uid", "name", "role")


@dataclass(frozen=True)
class SessionUser:
    user_id: int
    display_name: str
    system_role: str

    @property
    def is_admin(self) -> bool:
        return self.system_role == "ADMIN"


def get_conn() -> Iterator[psycopg.Connection]:
    """요청 하나에 moa_app 연결 하나 (동기 의존성 → 스레드 풀에서 실행)."""
    with db.connect("app") as conn:
        yield conn


def current_user(request: Request) -> SessionUser:
    """FUNC-36: 서명된 세션 쿠키 moa_session에서 사용자를 꺼낸다. 없거나 서명 불일치면 401."""
    s = request.session
    if not all(k in s for k in SESSION_KEYS):
        raise NotAuthenticated()
    return SessionUser(int(s["uid"]), s["name"], s["role"])


Conn = Annotated[psycopg.Connection, Depends(get_conn)]
CurrentUser = Annotated[SessionUser, Depends(current_user)]


@dataclass(frozen=True)
class Membership:
    ledger_id: int
    role: str
    user: SessionUser


def ledger_member(ledger_id: Annotated[int, Path(gt=0)], user: CurrentUser, conn: Conn) -> Membership:
    """모든 /api/ledgers/{ledger_id}/… 라우트의 구성원 확인. 구성원이 아니면 403 NOT_A_MEMBER.

    역할별 쓰기 권한은 여기서 판정하지 않는다 — RLS가 거부하면 403 FORBIDDEN이 된다.
    """
    with db.transaction(conn, user.user_id, read_only=True) as cur:
        role = get_member_role(cur, ledger_id)
    if role is None:
        raise NotAMember()
    return Membership(ledger_id, role, user)


Member = Annotated[Membership, Depends(ledger_member)]
