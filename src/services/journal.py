"""전표 기록 (FUNC-17 ~ FUNC-19). 수정·취소(FUNC-20~22)는 5단계.

create_entry() 한 번 = 트랜잭션 하나:
  라인 정렬(QRY-14) → 헤더(QRY-15) → 라인 한 문장(QRY-16, 트리거가 잔액·엄격 예산 처리)
  → 태그(QRY-19·20) → 새 잔액(QRY-17) → COMMIT(지연 트리거가 차대·형식 검사)
  → 커밋 뒤 예산 경고(QRY-29).
같은 Idempotency-Key(request_id)로 다시 오면 uq_entry_request 위반 → 새 트랜잭션에서 기존 전표를 돌려준다(QRY-18).
"""

from __future__ import annotations

import logging
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date
from uuid import UUID

import psycopg

from .. import db
from ..errors import Duplicate, FaultInjected, InvalidAccount
from . import budget
from .ledger_rules import Line, inject_unbalanced

log = logging.getLogger(__name__)


# --- 테스트 모드 장애 주입 (MOA_TEST_MODE=1에서만 API가 채운다) -----------------
@dataclass(frozen=True)
class Faults:
    fault: str | None = None                       # unbalanced | after_lines
    pauses: dict[str, float] = field(default_factory=dict)   # {"after_lines": 30.0, "before_commit": 1.0}
    isolation: str | None = None                   # "repeatable read" (격리 가드 확인용)

    def pause(self, stage: str) -> None:
        sec = self.pauses.get(stage)
        if sec:
            log.warning("X-Moa-Pause: %s %.1fs", stage, sec)
            time.sleep(sec)

    def fail(self, stage: str) -> None:
        if self.fault == stage:
            raise FaultInjected(f"테스트용 장애 주입 ({stage})")


NO_FAULTS = Faults()


@dataclass
class PostResult:
    entry_id: int
    lines: list[Line] = field(default_factory=list)
    balances: list[dict] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    replayed: bool = False


# --- FUNC-17 -----------------------------------------------------------------
def prepare_lines(cur: psycopg.Cursor, lines: Sequence[Line]) -> tuple[list[Line], dict[int, dict]]:
    """계정이 모두 보이는지(RLS) 확인하고 '지갑(account_id 순) → 수익·비용(account_id 순)'으로 정렬한다.

    지갑 행 잠금(fn_line_post의 조건부 UPDATE) 순서를 모든 요청에서 같게 만들어 교착을 막는다.
    반환: (정렬된 라인, {account_id: QRY-14 행})
    """
    ids = sorted({x.account_id for x in lines})
    rows = cur.execute(
        "SELECT account_id, ledger_id, account_type, wallet_type, parent_id,\n"
        "       COALESCE(parent_id, account_id) AS top_id, is_active\n"
        "FROM account\n"
        "WHERE account_id = ANY($1::bigint[])",
        [ids],
    ).fetchall()
    accounts = {r["account_id"]: r for r in rows}
    missing = [i for i in ids if i not in accounts]
    if missing:
        raise InvalidAccount(detail={"account_ids": missing})
    ordered = sorted(lines, key=lambda x: (accounts[x.account_id]["wallet_type"] is None, x.account_id))
    return ordered, accounts


# --- FUNC-19 -----------------------------------------------------------------
_TAG_UPSERT = (
    "WITH ins AS (\n"
    "    INSERT INTO tag (ledger_id, name)\n"
    "    SELECT DISTINCT $1::bigint, t FROM unnest($2::text[]) AS t\n"
    "    ON CONFLICT (ledger_id, name) DO NOTHING\n"
    "    RETURNING tag_id\n"
    ")\n"
    "SELECT tag_id FROM ins\n"
    "UNION ALL\n"
    "SELECT tag_id FROM tag WHERE ledger_id = $1 AND name = ANY($2::text[])"
)


def add_tags(cur: psycopg.Cursor, ledger_id: int, entry_id: int, names: Sequence[str]) -> list[int]:
    """태그 생성·조회 후 전표에 연결 (호출자 트랜잭션 안). 형식 위반(ck_tag_name)이면 전표 전체가 롤백된다."""
    uniq = list(dict.fromkeys(names))
    if not uniq:
        return []
    tag_ids = {r["tag_id"] for r in cur.execute(_TAG_UPSERT, [ledger_id, uniq]).fetchall()}
    if len(tag_ids) < len(uniq):
        # 다른 트랜잭션이 같은 태그를 동시에 만들고 막 커밋한 경우: ON CONFLICT가 건너뛰었지만
        # 같은 문장 스냅샷에는 안 보였다 → 새 스냅샷으로 한 번 더 조회
        tag_ids |= {r["tag_id"] for r in cur.execute(
            "SELECT tag_id FROM tag WHERE ledger_id = $1 AND name = ANY($2::text[])", [ledger_id, uniq]).fetchall()}
    cur.execute(
        "INSERT INTO entry_tag (entry_id, tag_id)\n"
        "SELECT $1, unnest($2::bigint[])\n"
        "ON CONFLICT DO NOTHING",
        [entry_id, sorted(tag_ids)],
    )
    return sorted(tag_ids)


# --- 트랜잭션 안에서 전표 1건 ------------------------------------------------------
def post_entry(cur: psycopg.Cursor, ledger_id: int, kind: str, lines: Sequence[Line], entry_date: date, *,
               description: str | None = None, merchant: str | None = None, tags: Sequence[str] = (),
               request_id: UUID | None = None, amends_entry_id: int | None = None,
               faults: Faults = NO_FAULTS) -> tuple[PostResult, dict[int, dict]]:
    """호출자 트랜잭션 안에서 헤더·라인·태그를 넣고 새 잔액을 읽는다 (지갑 추가의 OPENING 전표도 이걸 쓴다)."""
    ordered, accounts = prepare_lines(cur, lines)                                     # FUNC-17 / QRY-14
    if faults.fault == "unbalanced":
        ordered = inject_unbalanced(ordered)

    entry_id = cur.execute(                                                           # QRY-15
        "INSERT INTO journal_entry (ledger_id, entry_date, entry_kind, description, merchant,\n"
        "                           amends_entry_id, request_id, created_by)\n"
        "VALUES ($1, $2, $3, $4, $5, $6, $7, app_uid())\n"
        "RETURNING entry_id",
        [ledger_id, entry_date, kind, description, merchant, amends_entry_id, request_id],
    ).fetchone()["entry_id"]

    cur.execute(                                                                      # QRY-16 (한 문장)
        "INSERT INTO journal_line (entry_id, ledger_id, line_no, account_id, debit, credit)\n"
        "SELECT $1, $2, t.ord, t.account_id, t.debit, t.credit\n"
        "FROM unnest($3::bigint[], $4::bigint[], $5::bigint[])\n"
        "     WITH ORDINALITY AS t(account_id, debit, credit, ord)\n"
        "ORDER BY t.ord",
        [entry_id, ledger_id, [x.account_id for x in ordered], [x.debit for x in ordered],
         [x.credit for x in ordered]],
    )
    faults.fail("after_lines")
    faults.pause("after_lines")

    add_tags(cur, ledger_id, entry_id, tags)                                          # FUNC-19

    wallet_ids = [a for a, r in accounts.items() if r["wallet_type"] is not None]
    balances = cur.execute(                                                           # QRY-17
        "SELECT account_id, name, balance\n"
        "FROM account\n"
        "WHERE account_id = ANY($1::bigint[]) AND balance IS NOT NULL\n"
        "ORDER BY account_id",
        [wallet_ids],
    ).fetchall()
    return PostResult(entry_id, ordered, balances), accounts


# --- FUNC-18 -----------------------------------------------------------------
def create_entry(conn: psycopg.Connection, user_id: int, ledger_id: int, kind: str, lines: Sequence[Line],
                 entry_date: date, *, description: str | None = None, merchant: str | None = None,
                 tags: Sequence[str] = (), request_id: UUID | None = None,
                 amends_entry_id: int | None = None, faults: Faults = NO_FAULTS) -> PostResult:
    isolation = faults.isolation or "read committed"
    try:
        with db.transaction(conn, user_id, isolation=isolation) as cur:  # type: ignore[arg-type]
            result, accounts = post_entry(
                cur, ledger_id, kind, lines, entry_date, description=description, merchant=merchant,
                tags=tags, request_id=request_id, amends_entry_id=amends_entry_id, faults=faults)
            faults.pause("before_commit")
        # ← 여기서 COMMIT 완료 (지연 트리거 통과)
    except Duplicate as e:
        if request_id is None or e.constraint != "uq_entry_request":
            raise
        return replay(conn, user_id, ledger_id, request_id, e)

    top_ids = {r["top_id"] for r in accounts.values() if r["account_type"] == "EXPENSE"}
    if top_ids:
        with db.transaction(conn, user_id, read_only=True) as cur:                  # QRY-29 (커밋 뒤)
            result.warnings = budget.budget_warnings(cur, ledger_id, entry_date, top_ids)
    return result


def replay(conn: psycopg.Connection, user_id: int, ledger_id: int, request_id: UUID,
           original: Duplicate) -> PostResult:
    """같은 Idempotency-Key 재전송: 이미 저장된 전표 번호를 돌려준다 (QRY-18, 새 트랜잭션)."""
    with db.transaction(conn, user_id, read_only=True) as cur:
        row = cur.execute(
            "SELECT entry_id, entry_kind, entry_date, ledger_id\n"
            "FROM journal_entry\n"
            "WHERE request_id = $1",
            [request_id],
        ).fetchone()
    if row is None or row["ledger_id"] != ledger_id:
        # 다른 가계부(내가 볼 수 없는 곳 포함)에서 쓴 키 — 내용을 알려 주지 않고 중복으로만 응답
        raise Duplicate("이미 사용한 Idempotency-Key입니다", detail=original.detail,
                        constraint="uq_entry_request")
    return PostResult(row["entry_id"], replayed=True)
