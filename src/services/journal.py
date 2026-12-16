"""전표 기록·정정·조회 (FUNC-17 ~ FUNC-23).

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
from ..errors import Duplicate, FaultInjected, InvalidAccount, NotEditable, NotFound
from . import budget
from .ledger_rules import Line, inject_unbalanced

log = logging.getLogger(__name__)


# --- 테스트 모드 장애 주입 (MOA_TEST_MODE=1에서만 API가 채운다) -----------------
@dataclass(frozen=True)
class Faults:
    fault: str | None = None                       # unbalanced | after_lines | after_reverse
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


# --- FUNC-20 · FUNC-21: 취소·정정 (원 전표는 고치지 않고 역분개) -------------------------
_WALLETS_OF_ENTRY = (
    "SELECT l.account_id FROM journal_line l JOIN account a ON a.account_id = l.account_id\n"
    "WHERE l.entry_id = $1 AND a.wallet_type IS NOT NULL"
)
_BALANCES = (                                                                         # QRY-17
    "SELECT account_id, name, balance\n"
    "FROM account\n"
    "WHERE account_id = ANY($1::bigint[]) AND balance IS NOT NULL\n"
    "ORDER BY account_id"
)


def reverse_entry(cur: psycopg.Cursor, ledger_id: int, entry_id: int,
                  request_id: UUID | None = None) -> tuple[int, list[int]]:
    """호출자 트랜잭션 안에서 역분개 1건 (QRY-21 → 22 → 23). 반환: (역분개 id, 원 전표의 지갑 id들).

    행 잠금 없이 확인만 하고, 동시에 두 사람이 고치면 uq_entry_reverses가 판정한다(나중 사람 409 ALREADY_AMENDED).
    """
    target = cur.execute(                                                             # QRY-21
        "SELECT e.entry_id, e.entry_kind, e.entry_date, e.description, e.merchant\n"
        "FROM journal_entry e\n"
        "WHERE e.entry_id = $1\n"
        "  AND e.ledger_id = $2\n"
        "  AND e.entry_kind IN ('INCOME', 'EXPENSE', 'TRANSFER')\n"
        "  AND NOT EXISTS (SELECT 1 FROM journal_entry r WHERE r.reverses_entry_id = e.entry_id)",
        [entry_id, ledger_id],
    ).fetchone()
    if target is None:
        exists = cur.execute("SELECT 1 FROM journal_entry WHERE entry_id = $1 AND ledger_id = $2",
                             [entry_id, ledger_id]).fetchone()
        if exists is None:
            raise NotFound("전표를 찾을 수 없습니다")
        raise NotEditable(f"이미 취소되었거나 정정할 수 없는 전표입니다 (#{entry_id})")

    rev_id = cur.execute(                                                             # QRY-22
        "INSERT INTO journal_entry (ledger_id, entry_date, entry_kind, description,\n"
        "                           reverses_entry_id, request_id, created_by)\n"
        "SELECT ledger_id, entry_date, 'REVERSAL',\n"
        "       '취소: ' || COALESCE(description, merchant, entry_kind),\n"
        "       entry_id, $2, app_uid()\n"
        "FROM journal_entry\n"
        "WHERE entry_id = $1\n"
        "RETURNING entry_id",
        [entry_id, request_id],
    ).fetchone()["entry_id"]
    cur.execute(                                                                      # QRY-23
        "INSERT INTO journal_line (entry_id, ledger_id, line_no, account_id, debit, credit)\n"
        "SELECT $2, l.ledger_id,\n"
        "       row_number() OVER (ORDER BY (a.wallet_type IS NULL), l.account_id),\n"
        "       l.account_id, l.credit, l.debit\n"
        "FROM journal_line l\n"
        "JOIN account a ON a.account_id = l.account_id\n"
        "WHERE l.entry_id = $1\n"
        "ORDER BY (a.wallet_type IS NULL), l.account_id",
        [entry_id, rev_id],
    )
    wallets = [r["account_id"] for r in cur.execute(_WALLETS_OF_ENTRY, [entry_id]).fetchall()]
    return rev_id, wallets


@dataclass
class AmendResult:
    reversal_entry_id: int
    new_entry_id: int | None = None
    lines: list[Line] = field(default_factory=list)
    balances: list[dict] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    replayed: bool = False


def cancel_entry(conn: psycopg.Connection, user_id: int, ledger_id: int, entry_id: int, *,
                 request_id: UUID | None = None, faults: Faults = NO_FAULTS) -> AmendResult:
    """FUNC-20: 역분개 전표 1개. 수입 취소로 잔액이 0 미만이면 409 INSUFFICIENT_BALANCE."""
    try:
        with db.transaction(conn, user_id, isolation=faults.isolation or "read committed") as cur:  # type: ignore[arg-type]
            rev_id, wallets = reverse_entry(cur, ledger_id, entry_id, request_id)
            faults.fail("after_reverse")
            faults.pause("before_commit")
            balances = cur.execute(_BALANCES, [wallets]).fetchall()
    except Duplicate as e:
        if request_id is None or e.constraint != "uq_entry_request":
            raise
        return _replay_amend(conn, user_id, ledger_id, request_id, e)
    except NotEditable:
        # 같은 키 재전송이 앞 요청의 커밋 뒤에 오면 QRY-21이 먼저 0행이 된다 → 키로 찾아 재전송 처리
        if request_id is not None and (r := _find_by_request(conn, user_id, ledger_id, request_id)):
            return r
        raise
    return AmendResult(rev_id, balances=balances)


def amend_entry(conn: psycopg.Connection, user_id: int, ledger_id: int, entry_id: int, kind: str,
                lines: Sequence[Line], entry_date: date, *, description: str | None = None,
                merchant: str | None = None, tags: Sequence[str] = (), request_id: UUID | None = None,
                faults: Faults = NO_FAULTS) -> AmendResult:
    """FUNC-21: 한 트랜잭션에서 역분개 + 새 전표(amends_entry_id = 원 전표). Idempotency 키는 새 전표에 단다."""
    try:
        with db.transaction(conn, user_id, isolation=faults.isolation or "read committed") as cur:  # type: ignore[arg-type]
            rev_id, old_wallets = reverse_entry(cur, ledger_id, entry_id)
            faults.fail("after_reverse")
            result, accounts = post_entry(
                cur, ledger_id, kind, lines, entry_date, description=description, merchant=merchant,
                tags=tags, request_id=request_id, amends_entry_id=entry_id, faults=faults)
            wallets = sorted(set(old_wallets) | {a for a, r in accounts.items() if r["wallet_type"]})
            balances = cur.execute(_BALANCES, [wallets]).fetchall()
            faults.pause("before_commit")
    except Duplicate as e:
        if request_id is None or e.constraint != "uq_entry_request":
            raise
        return _replay_amend(conn, user_id, ledger_id, request_id, e)
    except NotEditable:
        if request_id is not None and (r := _find_by_request(conn, user_id, ledger_id, request_id)):
            return r
        raise

    out = AmendResult(rev_id, result.entry_id, result.lines, balances)
    top_ids = {r["top_id"] for r in accounts.values() if r["account_type"] == "EXPENSE"}
    if top_ids:
        with db.transaction(conn, user_id, read_only=True) as cur:
            out.warnings = budget.budget_warnings(cur, ledger_id, entry_date, top_ids)
    return out


def _replay_amend(conn: psycopg.Connection, user_id: int, ledger_id: int, request_id: UUID,
                  original: Duplicate) -> AmendResult:
    """취소·정정 재전송: 취소는 역분개에, 정정은 새 전표에 request_id가 있다."""
    r = _find_by_request(conn, user_id, ledger_id, request_id)
    if r is None:
        raise Duplicate("이미 사용한 Idempotency-Key입니다", detail=original.detail, constraint="uq_entry_request")
    return r


def _find_by_request(conn: psycopg.Connection, user_id: int, ledger_id: int,
                     request_id: UUID) -> AmendResult | None:
    with db.transaction(conn, user_id, read_only=True) as cur:
        row = cur.execute(
            "SELECT e.entry_id, e.ledger_id, e.entry_kind,\n"
            "       COALESCE(r.entry_id, e.entry_id) AS reversal_entry_id\n"
            "FROM journal_entry e\n"
            "LEFT JOIN journal_entry r ON r.reverses_entry_id = e.amends_entry_id\n"
            "WHERE e.request_id = $1",
            [request_id],
        ).fetchone()
    if row is None or row["ledger_id"] != ledger_id:
        return None
    new_id = None if row["entry_kind"] == "REVERSAL" else row["entry_id"]
    return AmendResult(row["reversal_entry_id"], new_id, replayed=True)


# --- FUNC-22: 전표 상세 -------------------------------------------------------------
def get_entry(cur: psycopg.Cursor, ledger_id: int, entry_id: int) -> dict:
    """QRY-24 (+ 이 전표를 고친 새 전표 amended_by). 다른 가계부 전표도 404."""
    rows = cur.execute(
        "SELECT e.entry_id, e.entry_date, e.entry_kind, e.description, e.merchant,\n"
        "       u.display_name                                 AS created_by_name,\n"
        "       e.reverses_entry_id, e.amends_entry_id,\n"
        "       r.entry_id                                     AS reversed_by,\n"
        "       n.entry_id                                     AS amended_by,\n"
        "       l.line_no, l.account_id, a.name AS account_name, a.account_type, l.debit, l.credit,\n"
        "       ARRAY(SELECT g.name FROM entry_tag et JOIN tag g ON g.tag_id = et.tag_id\n"
        "              WHERE et.entry_id = e.entry_id ORDER BY g.name) AS tags\n"
        "FROM journal_entry e\n"
        "JOIN app_user u        ON u.user_id = e.created_by\n"
        "JOIN journal_line l    ON l.entry_id = e.entry_id\n"
        "JOIN account a         ON a.account_id = l.account_id\n"
        "LEFT JOIN journal_entry r ON r.reverses_entry_id = e.entry_id\n"
        "LEFT JOIN journal_entry n ON n.amends_entry_id = e.entry_id\n"
        "WHERE e.entry_id = $1 AND e.ledger_id = $2\n"
        "ORDER BY l.line_no",
        [entry_id, ledger_id],
    ).fetchall()
    if not rows:
        raise NotFound("전표를 찾을 수 없습니다")
    h = rows[0]
    return {
        "entry_id": h["entry_id"], "entry_date": h["entry_date"], "kind": h["entry_kind"],
        "description": h["description"], "merchant": h["merchant"], "created_by": h["created_by_name"],
        "reverses_entry_id": h["reverses_entry_id"], "amends_entry_id": h["amends_entry_id"],
        "reversed_by": h["reversed_by"], "amended_by": h["amended_by"], "tags": list(h["tags"]),
        "lines": [{"line_no": r["line_no"], "account_id": r["account_id"], "account": r["account_name"],
                   "account_type": r["account_type"], "debit": r["debit"], "credit": r["credit"]} for r in rows],
    }


# --- FUNC-23: 거래 검색 -------------------------------------------------------------
SORTS = {
    "date_desc": "s.entry_date DESC, s.entry_id DESC",
    "date_asc": "s.entry_date ASC, s.entry_id ASC",
    "amount_desc": "s.amount DESC, s.entry_date DESC, s.entry_id DESC",
    "amount_asc": "s.amount ASC, s.entry_date ASC, s.entry_id ASC",
}


@dataclass(frozen=True)
class SearchFilter:
    date_from: date
    date_to: date
    kind: str | None = None
    account_id: int | None = None      # 대분류면 하위 소분류 포함, 지갑도 가능
    min_amount: int | None = None
    max_amount: int | None = None
    q: str | None = None               # 가맹점·메모 부분 일치 (%·_ 이스케이프)
    tag: str | None = None


def _escape_like(s: str) -> str:
    return s.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _search_cte(f: SearchFilter) -> tuple[str, str, list]:
    """QRY-25/26의 공통 부분. 값 있는 조건만 붙인다. 반환: (CTE, 바깥 WHERE, 파라미터)."""
    params: list = [None]          # $1 자리 (ledger_id, 호출 시 채움)
    def p(v) -> str:
        params.append(v)
        return f"${len(params)}"

    inner = [f"e.entry_date BETWEEN {p(f.date_from)} AND {p(f.date_to)}"]
    if f.kind:
        inner.append(f"e.entry_kind = {p(f.kind)}")
    if f.q:
        inner.append("(coalesce(e.merchant, '') || ' ' || coalesce(e.description, ''))"
                     f" ILIKE '%' || {p(_escape_like(f.q))} || '%' ESCAPE '\\'")
    if f.tag:
        inner.append("EXISTS (SELECT 1 FROM entry_tag et JOIN tag g ON g.tag_id = et.tag_id\n"
                     f"         WHERE et.entry_id = e.entry_id AND g.name = {p(f.tag)})")
    hit = f"bool_or(l.account_id = {p(f.account_id)} OR a.parent_id = $" + str(len(params)) + ")" \
        if f.account_id is not None else "NULL::boolean"
    outer = ["true"]
    if f.account_id is not None:
        outer.append("s.hit_account")
    if f.min_amount is not None:
        outer.append(f"s.amount >= {p(f.min_amount)}")
    if f.max_amount is not None:
        outer.append(f"s.amount <= {p(f.max_amount)}")

    cte = (
        "WITH s AS (\n"
        "    SELECT e.entry_id, e.entry_date, e.entry_kind, e.merchant, e.description, e.created_by,\n"
        "           SUM(l.debit) AS amount,\n"
        "           string_agg(a.name, ' / ' ORDER BY l.line_no) FILTER (WHERE l.debit  > 0) AS debit_accounts,\n"
        "           string_agg(a.name, ' / ' ORDER BY l.line_no) FILTER (WHERE l.credit > 0) AS credit_accounts,\n"
        f"           {hit} AS hit_account\n"
        "    FROM journal_entry e\n"
        "    JOIN journal_line l ON l.entry_id = e.entry_id\n"
        "    JOIN account a      ON a.account_id = l.account_id\n"
        "    WHERE e.ledger_id = $1\n"
        "      AND e.entry_kind <> 'REVERSAL'\n"
        "      AND NOT EXISTS (SELECT 1 FROM journal_entry r WHERE r.reverses_entry_id = e.entry_id)\n"
        + "".join(f"      AND {c}\n" for c in inner) +
        "    GROUP BY e.entry_id\n"
        ")\n"
    )
    return cte, " AND ".join(outer), params


def search_entries(cur: psycopg.Cursor, ledger_id: int, f: SearchFilter, sort: str = "date_desc",
                   page: int = 1, size: int = 20) -> dict:
    """QRY-25 + QRY-26. 호출자가 REPEATABLE READ READ ONLY 트랜잭션을 연다(목록과 합계가 같은 스냅샷)."""
    order = SORTS[sort]                                    # 화이트리스트 (API에서 Literal로 이미 검증)
    cte, where, params = _search_cte(f)
    params[0] = ledger_id
    n = len(params)
    items = cur.execute(
        cte +
        "SELECT s.entry_id, s.entry_date, s.entry_kind AS kind, s.amount,\n"
        "       s.debit_accounts, s.credit_accounts, s.merchant, s.description,\n"
        "       u.display_name AS created_by\n"
        "FROM s\n"
        "JOIN app_user u ON u.user_id = s.created_by\n"
        f"WHERE {where}\n"
        f"ORDER BY {order}\n"
        f"LIMIT ${n + 1} OFFSET ${n + 2}",
        params + [size, (page - 1) * size],
    ).fetchall()
    total = cur.execute(
        cte +
        "SELECT COUNT(*) AS total_count, COALESCE(SUM(s.amount), 0) AS total_amount\n"
        "FROM s\n"
        f"WHERE {where}",
        params,
    ).fetchone()
    count = int(total["total_count"])
    return {"items": items, "total_count": count, "total_amount": int(total["total_amount"]),
            "page": page, "pages": -(-count // size)}
