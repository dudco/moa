"""전표 기록 API (FEAT-04·05, FUNC-16 ~ FUNC-19). 조회·수정·취소는 5단계.

POST /api/ledgers/{id}/entries
  Idempotency-Key: <UUID>  → journal_entry.request_id. 같은 키 재전송은 200 + Idempotent-Replayed: true
  MOA_TEST_MODE=1일 때만 장애 주입 헤더:
    X-Moa-Fault: unbalanced | after_lines
    X-Moa-Pause: after_lines:<초> | before_commit:<초>   (쉼표로 여러 개)
    X-Moa-Isolation: repeatable_read | serializable      (격리 가드 확인용)
"""

from __future__ import annotations

from datetime import date
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Header, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, StringConstraints

from ..config import get_settings
from ..errors import ValidationFailed
from ..services import journal
from ..services.ledger_rules import MAX_AMOUNT, build_lines
from .deps import Conn, Member

router = APIRouter(prefix="/api/ledgers/{ledger_id}", tags=["entries"])

TagName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=20)]
Amount = Annotated[int, Field(gt=0, le=MAX_AMOUNT)]


class SplitIn(BaseModel):
    account_id: int = Field(gt=0)
    amount: Amount


class EntryIn(BaseModel):
    kind: Literal["EXPENSE", "INCOME", "TRANSFER"] = "EXPENSE"
    entry_date: date = Field(default_factory=date.today)
    wallet_id: int = Field(gt=0)                         # 지출·이체: 나가는 지갑 / 수입: 들어오는 지갑
    splits: list[SplitIn] = Field(default_factory=list, max_length=20)   # 지출·수입의 분류 계정별 금액
    to_wallet_id: int | None = Field(None, gt=0)          # 이체: 받는 지갑
    amount: Amount | None = None                          # 이체 금액
    merchant: Annotated[str, StringConstraints(strip_whitespace=True, max_length=50)] | None = None
    description: Annotated[str, StringConstraints(strip_whitespace=True, max_length=200)] | None = None
    tags: list[TagName] = Field(default_factory=list, max_length=10)  # 형식(공백·#·쉼표 금지)은 DB가 검사


class LineOut(BaseModel):
    account_id: int
    debit: int
    credit: int


class BalanceOut(BaseModel):
    account_id: int
    name: str
    balance: int


class EntryOut(BaseModel):
    entry_id: int
    lines: list[LineOut]
    balances: list[BalanceOut]
    warnings: list[str]


_FAULTS = {"unbalanced", "after_lines"}
_PAUSE_STAGES = {"after_lines", "before_commit"}
_ISOLATIONS = {"read_committed": "read committed", "repeatable_read": "repeatable read",
               "serializable": "serializable"}


def parse_faults(fault: str | None, pause: str | None, isolation: str | None) -> journal.Faults:
    """테스트 헤더 → Faults. MOA_TEST_MODE가 아니면 헤더를 무시한다."""
    if not get_settings().test_mode or not (fault or pause or isolation):
        return journal.NO_FAULTS
    errors = []
    if fault and fault not in _FAULTS:
        errors.append({"field": "X-Moa-Fault", "message": f"{sorted(_FAULTS)} 중 하나"})
    pauses: dict[str, float] = {}
    for part in filter(None, (p.strip() for p in (pause or "").split(","))):
        stage, _, sec = part.partition(":")
        try:
            value = float(sec)
        except ValueError:
            value = -1
        if stage not in _PAUSE_STAGES or not 0 <= value <= 60:
            errors.append({"field": "X-Moa-Pause", "message": "after_lines:<초> 또는 before_commit:<초> (0~60)"})
        else:
            pauses[stage] = value
    if isolation and isolation not in _ISOLATIONS:
        errors.append({"field": "X-Moa-Isolation", "message": f"{sorted(_ISOLATIONS)} 중 하나"})
    if errors:
        raise ValidationFailed(detail=errors)
    return journal.Faults(fault, pauses, _ISOLATIONS.get(isolation or ""))


@router.post("/entries", status_code=status.HTTP_201_CREATED, response_model=EntryOut,
             responses={200: {"description": "같은 Idempotency-Key 재전송: {entry_id, replayed: true}"}})
def create_entry(
    body: EntryIn, m: Member, conn: Conn,
    idempotency_key: Annotated[UUID | None, Header(alias="Idempotency-Key")] = None,
    x_moa_fault: Annotated[str | None, Header(alias="X-Moa-Fault")] = None,
    x_moa_pause: Annotated[str | None, Header(alias="X-Moa-Pause")] = None,
    x_moa_isolation: Annotated[str | None, Header(alias="X-Moa-Isolation")] = None,
):
    """FUNC-18. 잔액 부족·엄격 예산 초과 409, 차대 불일치·태그 형식·계정 오류 422, VIEWER 403."""
    faults = parse_faults(x_moa_fault, x_moa_pause, x_moa_isolation)
    if body.kind == "TRANSFER":
        if body.amount is None:
            raise ValidationFailed(detail=[{"field": "amount", "message": "이체 금액을 입력하세요"}])
        splits = [(0, body.amount)]
    else:
        splits = [(s.account_id, s.amount) for s in body.splits]
    lines = build_lines(body.kind, body.wallet_id, splits, body.to_wallet_id)          # FUNC-16

    result = journal.create_entry(
        conn, m.user.user_id, m.ledger_id, body.kind, lines, body.entry_date,
        description=body.description or None, merchant=body.merchant or None, tags=body.tags,
        request_id=idempotency_key, faults=faults)
    if result.replayed:
        return JSONResponse({"entry_id": result.entry_id, "replayed": True}, status_code=200,
                            headers={"Idempotent-Replayed": "true"})
    return {"entry_id": result.entry_id, "lines": [x.as_dict() for x in result.lines],
            "balances": result.balances, "warnings": result.warnings}
