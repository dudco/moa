"""가계부 API. 2단계에서는 GET /api/ledgers(FUNC-09)만, 나머지는 3단계."""

from __future__ import annotations

from datetime import date

from fastapi import APIRouter
from pydantic import BaseModel

from .. import db
from ..services import ledger as svc
from .deps import Conn, CurrentUser

router = APIRouter(prefix="/api/ledgers", tags=["ledgers"])


class LedgerSummary(BaseModel):
    ledger_id: int
    name: str
    role: str
    member_count: int
    last_entry_date: date | None


@router.get("", response_model=list[LedgerSummary])
def list_ledgers(user: CurrentUser, conn: Conn) -> list[dict]:
    with db.transaction(conn, user.user_id, read_only=True) as cur:
        return svc.list_ledgers(cur)
