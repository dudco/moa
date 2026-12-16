"""전표 API (FEAT-04~07, FUNC-16 ~ FUNC-23): 기록·검색·상세·취소·정정.

POST /api/ledgers/{id}/entries
  Idempotency-Key: <UUID>  → journal_entry.request_id. 같은 키 재전송은 200 + Idempotent-Replayed: true
  MOA_TEST_MODE=1일 때만 장애 주입 헤더:
    X-Moa-Fault: unbalanced | after_lines | after_reverse(취소·정정)
    X-Moa-Pause: after_lines:<초> | before_commit:<초>   (쉼표로 여러 개)
    X-Moa-Isolation: repeatable_read | serializable      (격리 가드 확인용)
"""

from __future__ import annotations

import calendar
from datetime import date
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Header, Path, Query, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, StringConstraints

from .. import db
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


_FAULTS = {"unbalanced", "after_lines", "after_reverse"}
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


IdemKey = Annotated[UUID | None, Header(alias="Idempotency-Key")]
FaultH = Annotated[str | None, Header(alias="X-Moa-Fault")]
PauseH = Annotated[str | None, Header(alias="X-Moa-Pause")]
IsoH = Annotated[str | None, Header(alias="X-Moa-Isolation")]
EntryId = Annotated[int, Path(gt=0)]


def _lines_of(body: EntryIn):
    """FUNC-16: 본문 → 분개 라인."""
    if body.kind == "TRANSFER":
        if body.amount is None:
            raise ValidationFailed(detail=[{"field": "amount", "message": "이체 금액을 입력하세요"}])
        splits = [(0, body.amount)]
    else:
        splits = [(s.account_id, s.amount) for s in body.splits]
    return build_lines(body.kind, body.wallet_id, splits, body.to_wallet_id)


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
    lines = _lines_of(body)

    result = journal.create_entry(
        conn, m.user.user_id, m.ledger_id, body.kind, lines, body.entry_date,
        description=body.description or None, merchant=body.merchant or None, tags=body.tags,
        request_id=idempotency_key, faults=faults)
    if result.replayed:
        return JSONResponse({"entry_id": result.entry_id, "replayed": True}, status_code=200,
                            headers={"Idempotent-Replayed": "true"})
    return {"entry_id": result.entry_id, "lines": [x.as_dict() for x in result.lines],
            "balances": result.balances, "warnings": result.warnings}


# --- 검색 · 상세 -----------------------------------------------------------------------
class SearchItem(BaseModel):
    entry_id: int
    entry_date: date
    kind: str
    amount: int
    debit_accounts: str | None
    credit_accounts: str | None
    merchant: str | None
    description: str | None
    created_by: str


class SearchPage(BaseModel):
    items: list[SearchItem]
    total_count: int
    total_amount: int
    page: int
    pages: int


def _this_month() -> tuple[date, date]:
    t = date.today()
    return t.replace(day=1), t.replace(day=calendar.monthrange(t.year, t.month)[1])


@router.get("/entries", response_model=SearchPage)
def search_entries(
    m: Member, conn: Conn,
    date_from: Annotated[date | None, Query(alias="from")] = None,
    date_to: Annotated[date | None, Query(alias="to")] = None,
    kind: Literal["EXPENSE", "INCOME", "TRANSFER", "OPENING"] | None = None,
    account: Annotated[int | None, Query(gt=0)] = None,
    min: Annotated[int | None, Query(ge=0, le=MAX_AMOUNT)] = None,   # noqa: A002
    max: Annotated[int | None, Query(ge=0, le=MAX_AMOUNT)] = None,   # noqa: A002
    q: Annotated[str | None, Query(max_length=50)] = None,
    tag: Annotated[str | None, Query(max_length=20)] = None,
    sort: Literal["date_desc", "date_asc", "amount_desc", "amount_asc"] = "date_desc",
    page: Annotated[int, Query(ge=1, le=100_000)] = 1,
    size: Annotated[int, Query(ge=1, le=100)] = 20,
) -> dict:
    """FUNC-23: 값 있는 조건만 붙이고, 목록·건수·합계를 REPEATABLE READ READ ONLY 한 스냅샷에서."""
    d_from, d_to = _this_month()
    f = journal.SearchFilter(date_from or d_from, date_to or d_to, kind, account, min, max,
                             (q or "").strip() or None, (tag or "").strip() or None)
    if f.date_from > f.date_to:
        raise ValidationFailed(detail=[{"field": "from", "message": "시작일이 종료일보다 늦습니다"}])
    with db.transaction(conn, m.user.user_id, read_only=True, isolation="repeatable read") as cur:
        return journal.search_entries(cur, m.ledger_id, f, sort, page, size)


class DetailLine(BaseModel):
    line_no: int
    account_id: int
    account: str
    account_type: str
    debit: int
    credit: int


class EntryDetail(BaseModel):
    entry_id: int
    entry_date: date
    kind: str
    description: str | None
    merchant: str | None
    created_by: str
    reverses_entry_id: int | None
    amends_entry_id: int | None
    reversed_by: int | None          # 이 전표를 취소한 역분개
    amended_by: int | None           # 이 전표를 고친 새 전표
    tags: list[str]
    lines: list[DetailLine]


@router.get("/entries/{entry_id}", response_model=EntryDetail)
def get_entry(m: Member, conn: Conn, entry_id: EntryId) -> dict:
    """FUNC-22. 다른 가계부 전표는 404."""
    with db.transaction(conn, m.user.user_id, read_only=True) as cur:
        return journal.get_entry(cur, m.ledger_id, entry_id)


# --- 취소 · 정정 ---------------------------------------------------------------------
class CancelOut(BaseModel):
    reversal_entry_id: int
    balances: list[BalanceOut]


class AmendOut(BaseModel):
    reversal_entry_id: int
    new_entry_id: int
    lines: list[LineOut]
    balances: list[BalanceOut]
    warnings: list[str]


def _replayed(r: journal.AmendResult) -> JSONResponse:
    body = {"reversal_entry_id": r.reversal_entry_id, "replayed": True}
    if r.new_entry_id is not None:
        body["new_entry_id"] = r.new_entry_id
    return JSONResponse(body, status_code=200, headers={"Idempotent-Replayed": "true"})


@router.post("/entries/{entry_id}/cancel", status_code=status.HTTP_201_CREATED, response_model=CancelOut)
def cancel_entry(m: Member, conn: Conn, entry_id: EntryId, idempotency_key: IdemKey = None,
                 x_moa_fault: FaultH = None, x_moa_pause: PauseH = None, x_moa_isolation: IsoH = None):
    """FUNC-20: 역분개. 이미 취소·정정됐거나 기초 잔액·역분개 전표면 409 NOT_EDITABLE."""
    faults = parse_faults(x_moa_fault, x_moa_pause, x_moa_isolation)
    r = journal.cancel_entry(conn, m.user.user_id, m.ledger_id, entry_id,
                             request_id=idempotency_key, faults=faults)
    if r.replayed:
        return _replayed(r)
    return {"reversal_entry_id": r.reversal_entry_id, "balances": r.balances}


@router.post("/entries/{entry_id}/amend", status_code=status.HTTP_201_CREATED, response_model=AmendOut)
def amend_entry(body: EntryIn, m: Member, conn: Conn, entry_id: EntryId, idempotency_key: IdemKey = None,
                x_moa_fault: FaultH = None, x_moa_pause: PauseH = None, x_moa_isolation: IsoH = None):
    """FUNC-21: 역분개 + 새 전표 한 트랜잭션. 동시에 고치면 나중 사람 409 ALREADY_AMENDED."""
    faults = parse_faults(x_moa_fault, x_moa_pause, x_moa_isolation)
    lines = _lines_of(body)
    r = journal.amend_entry(conn, m.user.user_id, m.ledger_id, entry_id, body.kind, lines, body.entry_date,
                            description=body.description or None, merchant=body.merchant or None,
                            tags=body.tags, request_id=idempotency_key, faults=faults)
    if r.replayed:
        return _replayed(r)
    return {"reversal_entry_id": r.reversal_entry_id, "new_entry_id": r.new_entry_id,
            "lines": [x.as_dict() for x in r.lines], "balances": r.balances, "warnings": r.warnings}
