"""예산·보고서 API (FEAT-08~10, FUNC-24 ~ FUNC-26, FUNC-34).

{month}는 그 달의 아무 날짜(보통 1일, 예: 2026-11-01)이며 그 달 1일로 맞춘다.
"""

from __future__ import annotations

from datetime import date
from typing import Annotated

from fastapi import APIRouter, Response, status
from pydantic import BaseModel, Field

from .. import db
from ..services import budget as svc
from ..services import report
from ..services.ledger_rules import MAX_AMOUNT
from .deps import Conn, Member

router = APIRouter(prefix="/api/ledgers/{ledger_id}", tags=["budgets"])


class BudgetRow(BaseModel):
    budget_id: int
    account_id: int | None          # None = 월 전체 예산
    account: str
    budget: int
    spent: int
    remaining: int
    used_pct: float | None
    is_strict: bool
    alert_ratio: float
    status: str                     # OK | WARN | OVER


class BudgetIn(BaseModel):
    account_id: int | None = Field(None, gt=0)
    amount: int = Field(ge=0, le=MAX_AMOUNT)
    alert_ratio: Annotated[float, Field(gt=0, le=1, multiple_of=0.01)] = 0.8
    is_strict: bool = False


class BudgetOut(BaseModel):
    budget_id: int
    inserted: bool


class CopyOut(BaseModel):
    copied: int


@router.get("/budgets/{month}", response_model=list[BudgetRow])
def get_budget_status(m: Member, conn: Conn, month: date) -> list[dict]:
    """FUNC-26: 예산 대비 사용액·잔여·집행률·상태."""
    with db.transaction(conn, m.user.user_id, read_only=True) as cur:
        return svc.get_budget_status(cur, m.ledger_id, month)


@router.put("/budgets/{month}", response_model=BudgetOut,
            responses={201: {"description": "새로 만듦"}, 200: {"description": "수정함"}})
def set_budget(body: BudgetIn, m: Member, conn: Conn, month: date, response: Response) -> dict:
    """FUNC-24: upsert. 새로 만들면 201, 고치면 200. OWNER만(RLS), 비용 대분류만(트리거)."""
    with db.transaction(conn, m.user.user_id) as cur:
        budget_id, inserted = svc.set_budget(cur, m.ledger_id, month, body.account_id, body.amount,
                                             round(body.alert_ratio, 2), body.is_strict)
    response.status_code = status.HTTP_201_CREATED if inserted else status.HTTP_200_OK
    return {"budget_id": budget_id, "inserted": inserted}


@router.post("/budgets/{month}/copy-from/{src}", response_model=CopyOut)
def copy_budgets(m: Member, conn: Conn, month: date, src: date) -> dict:
    """FUNC-25: 지난달(src) 예산을 이 달로 복사. 이미 있는 분류는 건너뜀."""
    with db.transaction(conn, m.user.user_id) as cur:
        return {"copied": svc.copy_budgets(cur, m.ledger_id, src, month)}


# --- 보고서 ---------------------------------------------------------------------------
class TrendRow(BaseModel):
    month: str
    revenue: int
    expense: int
    net_income: int
    saving_rate_pct: float | None
    total_budget: int | None


class BreakdownRow(BaseModel):
    rank: int
    account: str
    entries: int
    amount: int
    share_pct: float | None
    prev_amount: int
    diff: int


class MemberRow(BaseModel):
    name: str
    role: str
    entries: int
    total: int
    max_amount: int | None


class TagRow(BaseModel):
    tag: str
    entries: int
    total: int
    first_date: date
    last_date: date


class SheetRow(BaseModel):
    label: str
    amount: int


class BalanceSheet(BaseModel):
    as_of: date
    rows: list[SheetRow]


class Report(BaseModel):
    month: str
    pnl_trend: list[TrendRow]
    expense_breakdown: list[BreakdownRow]
    members: list[MemberRow]
    tags: list[TagRow]
    balance_sheet: BalanceSheet


@router.get("/report", response_model=Report, tags=["reports"])
def get_report(m: Member, conn: Conn, month: date | None = None) -> dict:
    """FUNC-34: ?month=2026-10-01. 한 스냅샷(REPEATABLE READ READ ONLY), 5초 넘으면 503 TIMEOUT."""
    return report.get_report(conn, m.user.user_id, m.ledger_id, month or date.today())
