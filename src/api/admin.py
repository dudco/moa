"""관리자 API (FEAT-12, FUNC-14·15·32·33) + 가계부 정기 거래 규칙 API (FUNC-31).

- 시스템 계정 추가·비활성화는 관리자 확인을 앱에서 하지 않는다 — RLS(is_admin())가 거부하면 403 FORBIDDEN.
- 정기 거래 [지금 실행]과 정합성 점검은 RLS를 우회하는 계정(moa_batch·moa_audit)을 쓰므로
  앱이 먼저 is_admin()을 확인한다 (아니면 403 "관리자만 사용할 수 있습니다").
"""

from __future__ import annotations

from datetime import date
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Path, Query, status
from pydantic import BaseModel, Field, StringConstraints

from .. import db
from ..errors import AdminOnly
from ..services import account as account_svc
from ..services import admin as svc
from ..services import recurring
from ..services.ledger_rules import MAX_AMOUNT
from .accounts import CategoryIn, DeactivateOut
from .deps import Conn, CurrentUser, Member, SessionUser

router = APIRouter(prefix="/api/admin", tags=["admin"])
ledger_router = APIRouter(prefix="/api/ledgers/{ledger_id}", tags=["recurring"])


def admin_user(user: CurrentUser, conn: Conn) -> SessionUser:
    """DB의 is_admin()으로 확인 (세션에 저장된 역할이 아니라 현재 값)."""
    with db.transaction(conn, user.user_id, read_only=True) as cur:
        if not svc.is_admin(cur):
            raise AdminOnly()
    return user


Admin = Annotated[SessionUser, Depends(admin_user)]


class SystemAccountOut(BaseModel):
    account_id: int
    scope: str


@router.post("/accounts", status_code=status.HTTP_201_CREATED, response_model=SystemAccountOut)
def create_system_account(body: CategoryIn, user: CurrentUser, conn: Conn) -> dict:
    """FUNC-15: ADMIN만 (RLS)."""
    with db.transaction(conn, user.user_id) as cur:
        aid = svc.create_system_category(cur, body.name, body.account_type, body.parent_id)
    return {"account_id": aid, "scope": "SYSTEM"}


@router.post("/accounts/{account_id}/deactivate", response_model=DeactivateOut)
def deactivate_system_account(user: CurrentUser, conn: Conn, account_id: Annotated[int, Path(gt=0)]) -> dict:
    """FUNC-14 (시스템 계정): ADMIN만 (RLS)."""
    with db.transaction(conn, user.user_id) as cur:
        account_svc.deactivate_account(cur, None, account_id, None)
    return {"account_id": account_id, "is_active": False}


class RunEntry(BaseModel):
    rule: int
    description: str | None
    entry_id: int
    date: date


class RunFailure(BaseModel):
    rule: int
    error: str
    message: str


class RunOut(BaseModel):
    run_date: date
    created: int
    skipped: int
    failed: int
    entries: list[RunEntry]
    failures: list[RunFailure]


@router.post("/recurring/run", response_model=RunOut)
def run_recurring(_: Admin, run_date: Annotated[date | None, Query(alias="date")] = None) -> dict:
    """FUNC-32: cron 배치와 같은 함수를 moa_batch 연결로."""
    with db.connect("batch") as batch:
        return recurring.run_recurring_rules(batch, run_date or date.today()).as_dict()


class Mismatch(BaseModel):
    ledger_id: int
    account_id: int
    name: str
    stored: int
    ledger_sum: int
    diff: int


class Unbalanced(BaseModel):
    ledger_id: int
    entry_id: int
    kind: str
    line_count: int
    debit_total: int
    credit_total: int


class TrialRow(BaseModel):
    ledger: str
    type: str
    debit_total: int
    credit_total: int
    diff: int


class IntegrityOut(BaseModel):
    balance_mismatches: list[Mismatch]
    unbalanced_entries: list[Unbalanced]
    trial_balance: list[TrialRow]


@router.get("/integrity", response_model=IntegrityOut)
def integrity(_: Admin, ledger_id: Annotated[int | None, Query(gt=0)] = None) -> dict:
    """FUNC-33: moa_audit 연결, 한 스냅샷. 0건이면 정상."""
    with db.connect("audit") as audit:
        return svc.check_ledger_integrity(audit, ledger_id)


# --- 가계부 정기 거래 규칙 (FUNC-31) ---------------------------------------------------------
class RuleIn(BaseModel):
    kind: Literal["INCOME", "EXPENSE"]
    wallet_id: int = Field(gt=0)
    account_id: int = Field(gt=0)
    amount: int = Field(gt=0, le=MAX_AMOUNT)
    day_of_month: int = Field(ge=1, le=31)
    start_month: date
    end_month: date | None = None
    description: Annotated[str, StringConstraints(strip_whitespace=True, max_length=200)] | None = None


class RuleOut(BaseModel):
    recurring_id: int
    next_run_date: date


class RuleRow(BaseModel):
    recurring_id: int
    kind: str
    wallet_id: int
    wallet: str
    account_id: int
    account: str
    amount: int
    day_of_month: int
    start_month: date
    end_month: date | None
    next_run_date: date
    description: str | None
    is_active: bool


@ledger_router.get("/recurring-rules", response_model=list[RuleRow])
def list_rules(m: Member, conn: Conn) -> list[dict]:
    with db.transaction(conn, m.user.user_id, read_only=True) as cur:
        return recurring.list_recurring_rules(cur, m.ledger_id)


@ledger_router.post("/recurring-rules", status_code=status.HTTP_201_CREATED, response_model=RuleOut)
def create_rule(body: RuleIn, m: Member, conn: Conn) -> dict:
    """FUNC-31: OWNER만 (RLS). 종료월이 시작월보다 앞이면 422 (ck_rr_period)."""
    with db.transaction(conn, m.user.user_id) as cur:
        return recurring.create_recurring_rule(
            cur, m.ledger_id, body.kind, body.wallet_id, body.account_id, body.amount, body.day_of_month,
            body.start_month, body.end_month, body.description or None)


@ledger_router.post("/recurring-rules/{recurring_id}/deactivate", response_model=dict)
def deactivate_rule(m: Member, conn: Conn, recurring_id: Annotated[int, Path(gt=0)]) -> dict:
    with db.transaction(conn, m.user.user_id) as cur:
        recurring.deactivate_recurring_rule(cur, m.ledger_id, recurring_id)
    return {"recurring_id": recurring_id, "is_active": False}
