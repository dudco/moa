"""지갑·계정과목 API (FEAT-03, FUNC-10 ~ FUNC-14)."""

from __future__ import annotations

from datetime import date
from typing import Annotated, Literal

from fastapi import APIRouter, Path, Query, status
from pydantic import BaseModel, Field, StringConstraints

from .. import db
from ..services import account as svc
from ..services.ledger_rules import MAX_AMOUNT
from .deps import Conn, Member

router = APIRouter(prefix="/api/ledgers/{ledger_id}", tags=["accounts"])

Name30 = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=30)]
CategoryType = Literal["REVENUE", "EXPENSE"]


class WalletIn(BaseModel):
    name: Name30
    wallet_type: Literal["CASH", "BANK", "SAVINGS", "CARD"]
    opening_balance: int = Field(0, ge=0, le=MAX_AMOUNT)   # 카드는 기준일에 갚아야 할 금액
    opening_date: date | None = None


class WalletOut(BaseModel):
    account_id: int
    account_type: str
    balance: int
    opening_entry_id: int | None


class WalletRow(BaseModel):
    account_id: int
    name: str
    account_type: str
    wallet_type: str
    balance: int
    is_active: bool
    month_increase: int
    month_decrease: int


class WalletList(BaseModel):
    wallets: list[WalletRow]
    net_worth: int


class CategoryIn(BaseModel):
    name: Name30
    account_type: CategoryType
    parent_id: int | None = Field(None, gt=0)


class CategoryChild(BaseModel):
    account_id: int
    name: str
    is_system: bool


class CategoryNode(CategoryChild):
    children: list[CategoryChild]


class AccountIdOut(BaseModel):
    account_id: int


class DeactivateOut(BaseModel):
    account_id: int
    is_active: bool


@router.get("/wallets", response_model=WalletList)
def list_wallets(m: Member, conn: Conn, month: date | None = None) -> dict:
    """FUNC-11: ?month=2026-11-01 (날짜는 그 달 1일로 맞춘다, 없으면 이번 달)."""
    with db.transaction(conn, m.user.user_id, read_only=True) as cur:
        return svc.list_wallets(cur, m.ledger_id, month or date.today())


@router.post("/wallets", status_code=status.HTTP_201_CREATED, response_model=WalletOut)
def create_wallet(body: WalletIn, m: Member, conn: Conn) -> dict:
    """FUNC-10: OWNER만 (RLS). 기초 잔액이 있으면 같은 트랜잭션에서 OPENING 전표."""
    with db.transaction(conn, m.user.user_id) as cur:
        return svc.create_wallet(cur, m.ledger_id, body.name, body.wallet_type,
                                 body.opening_balance, body.opening_date)


@router.get("/accounts", response_model=list[CategoryNode])
def list_categories(m: Member, conn: Conn,
                    type: Annotated[CategoryType, Query()] = "EXPENSE") -> list[dict]:  # noqa: A002
    """FUNC-13: ?type=EXPENSE|REVENUE."""
    with db.transaction(conn, m.user.user_id, read_only=True) as cur:
        return svc.list_categories(cur, m.ledger_id, type)


@router.post("/accounts", status_code=status.HTTP_201_CREATED, response_model=AccountIdOut)
def create_category(body: CategoryIn, m: Member, conn: Conn) -> dict:
    """FUNC-12: 3단계·유형 불일치는 트리거/복합 FK가 422로."""
    with db.transaction(conn, m.user.user_id) as cur:
        return {"account_id": svc.create_category(cur, m.ledger_id, body.name, body.account_type, body.parent_id)}


@router.post("/accounts/{account_id}/deactivate", response_model=DeactivateOut)
def deactivate_account(m: Member, conn: Conn, account_id: Annotated[int, Path(gt=0)]) -> dict:
    """FUNC-14: 가계부 계정(지갑 포함). 시스템 계정은 관리자 API(6단계)."""
    with db.transaction(conn, m.user.user_id) as cur:
        svc.deactivate_account(cur, m.ledger_id, account_id, m.role)
    return {"account_id": account_id, "is_active": False}
