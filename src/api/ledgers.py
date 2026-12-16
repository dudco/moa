"""가계부·구성원 API (FEAT-02, FUNC-05 ~ FUNC-09)."""

from __future__ import annotations

from datetime import date, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Path, Response, status
from pydantic import BaseModel, StringConstraints

from .. import db
from ..services import ledger as svc
from .auth import Email
from .deps import Conn, CurrentUser, Member

router = APIRouter(prefix="/api/ledgers", tags=["ledgers"])

Name40 = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=40)]
MemberRole = Literal["EDITOR", "VIEWER"]        # OWNER는 가계부를 만든 사람 1명 (uq_member_single_owner)


class LedgerSummary(BaseModel):
    ledger_id: int
    name: str
    role: str
    member_count: int
    last_entry_date: date | None


class LedgerIn(BaseModel):
    name: Name40


class LedgerOut(BaseModel):
    ledger_id: int
    my_role: str


class MemberRow(BaseModel):
    user_id: int
    email: str
    display_name: str
    role: str
    joined_at: datetime


class MemberIn(BaseModel):
    email: Email
    role: MemberRole


class RoleIn(BaseModel):
    role: MemberRole


class MemberOut(BaseModel):
    user_id: int
    role: str


@router.get("", response_model=list[LedgerSummary])
def list_ledgers(user: CurrentUser, conn: Conn) -> list[dict]:
    """FUNC-09."""
    with db.transaction(conn, user.user_id, read_only=True) as cur:
        return svc.list_ledgers(cur)


@router.post("", status_code=status.HTTP_201_CREATED, response_model=LedgerOut)
def create_ledger(body: LedgerIn, user: CurrentUser, conn: Conn) -> dict:
    """FUNC-05: 만든 사람이 OWNER, 기초 순자산 계정이 함께 생긴다."""
    with db.transaction(conn, user.user_id) as cur:
        ledger_id = svc.create_ledger(cur, body.name)
    return {"ledger_id": ledger_id, "my_role": "OWNER"}


@router.get("/{ledger_id}/members", response_model=list[MemberRow])
def list_members(m: Member, conn: Conn) -> list[dict]:
    with db.transaction(conn, m.user.user_id, read_only=True) as cur:
        return svc.list_members(cur, m.ledger_id)


@router.post("/{ledger_id}/members", status_code=status.HTTP_201_CREATED, response_model=MemberOut)
def add_member(body: MemberIn, m: Member, conn: Conn) -> dict:
    """FUNC-06: OWNER만 (RLS). 없는 이메일 404 USER_NOT_FOUND, 이미 구성원 409 ALREADY_MEMBER."""
    with db.transaction(conn, m.user.user_id) as cur:
        user_id = svc.add_member(cur, m.ledger_id, body.email, body.role)
    return {"user_id": user_id, "role": body.role}


@router.patch("/{ledger_id}/members/{member_user_id}", response_model=MemberOut)
def update_member_role(body: RoleIn, m: Member, conn: Conn,
                       member_user_id: Annotated[int, Path(gt=0)]) -> dict:
    """FUNC-07."""
    with db.transaction(conn, m.user.user_id) as cur:
        role = svc.update_member_role(cur, m.ledger_id, member_user_id, body.role, m.role)
    return {"user_id": member_user_id, "role": role}


@router.delete("/{ledger_id}/members/{member_user_id}", status_code=status.HTTP_204_NO_CONTENT)
def remove_member(m: Member, conn: Conn, member_user_id: Annotated[int, Path(gt=0)]) -> Response:
    """FUNC-08: 제외된 사람이 만든 전표는 남는다."""
    with db.transaction(conn, m.user.user_id) as cur:
        svc.remove_member(cur, m.ledger_id, member_user_id, m.role)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
