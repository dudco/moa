"""FastAPI 의존성: 요청당 DB 연결, 세션 사용자(FUNC-36), 가계부 구성원 확인(FUNC-04)."""

from __future__ import annotations

import asyncio
import weakref
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Annotated

import psycopg
from fastapi import Depends, Path, Request
from fastapi.concurrency import run_in_threadpool

from .. import db
from ..errors import Busy, NotAMember, NotAuthenticated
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


_gates: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()


def _gate() -> asyncio.Semaphore:
    loop = asyncio.get_running_loop()
    gate = _gates.get(loop)
    if gate is None:
        gate = _gates[loop] = asyncio.Semaphore(db.POOL_SIZE["app"])
    return gate


async def get_conn() -> AsyncIterator[psycopg.Connection]:
    """요청 하나에 moa_app 연결 하나.

    연결 차례를 이벤트 루프의 세마포어(크기 = 풀 크기)에서 기다린다. 동기 의존성으로 풀을 기다리면
    대기 요청들이 스레드 풀(40개)을 모두 차지해, 연결을 가진 요청이 끝날 스레드를 못 얻는 기아가 생긴다
    (동시 이체 80건에서 503 발생 → 7단계에서 수정).
    """
    gate = _gate()
    try:
        await asyncio.wait_for(gate.acquire(), db.POOL_TIMEOUT)
    except TimeoutError:
        raise Busy(detail={"db": f"연결 대기 {db.POOL_TIMEOUT:g}초 초과"}) from None
    try:
        cm = db.connect("app")
        conn = await run_in_threadpool(cm.__enter__)
        try:
            yield conn
        except BaseException as e:
            if not await run_in_threadpool(cm.__exit__, type(e), e, e.__traceback__):
                raise
        else:
            await run_in_threadpool(cm.__exit__, None, None, None)
    finally:
        gate.release()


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
