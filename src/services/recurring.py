"""정기 거래 (FEAT-11, FUNC-31 · FUNC-32).

실행기(run_recurring_rules)는 moa_batch 계정(RLS 우회)으로 돈다. 경로는 두 가지이고 같은 함수를 쓴다.
  - cron 배치: python -m src.jobs.recurring [--date YYYY-MM-DD]
  - 관리자 화면 [지금 실행]: POST /api/admin/recurring/run?date=
규칙마다 별도 트랜잭션: FOR UPDATE SKIP LOCKED → 헤더 ON CONFLICT DO NOTHING → 라인 → 다음 실행일.
실행기 두 개가 동시에 돌아도 규칙·날짜마다 전표는 정확히 하나(uq_entry_recurring).
"""

from __future__ import annotations

import logging
from dataclasses import asdict, dataclass, field
from datetime import date

import psycopg

from .. import db
from ..errors import AppError, InvalidAccount, NotFound, PermissionDenied, ValidationFailed
from .ledger_rules import build_lines

log = logging.getLogger(__name__)

# --- FUNC-31: 규칙 등록 (moa_app, OWNER만 — RLS) ------------------------------------------


def create_recurring_rule(cur: psycopg.Cursor, ledger_id: int, kind: str, wallet_id: int, account_id: int,
                          amount: int, day_of_month: int, start_month: date, end_month: date | None = None,
                          description: str | None = None) -> dict:
    """계정 확인(QRY-14) 후 규칙 등록(QRY-35). 첫 실행일 = 시작월의 day_of_month(짧은 달은 말일)."""
    rows = {r["account_id"]: r for r in cur.execute(
        "SELECT account_id, ledger_id, account_type, wallet_type, is_active\n"
        "FROM account WHERE account_id = ANY($1::bigint[])", [[wallet_id, account_id]]).fetchall()}
    missing = [i for i in (wallet_id, account_id) if i not in rows]
    if missing:
        raise InvalidAccount(detail={"account_ids": missing})
    w, c = rows[wallet_id], rows[account_id]
    want = "REVENUE" if kind == "INCOME" else "EXPENSE"
    errors = []
    if w["wallet_type"] is None or w["ledger_id"] != ledger_id or not w["is_active"]:
        errors.append({"field": "wallet_id", "message": "이 가계부의 사용 중인 지갑을 고르세요"})
    if c["account_type"] != want or not c["is_active"]:
        errors.append({"field": "account_id", "message": f"{'수입' if kind == 'INCOME' else '지출'}에는 "
                                                         f"{'수익' if want == 'REVENUE' else '비용'} 계정을 고르세요"})
    if errors:
        raise ValidationFailed(detail=errors)
    row = cur.execute(
        "INSERT INTO recurring_rule (ledger_id, entry_kind, wallet_account_id, category_account_id, amount,\n"
        "                            day_of_month, start_month, end_month, next_run_date, description, created_by)\n"
        "VALUES ($1, $2, $3, $4, $5, $6, $7, $8,\n"
        "        $7::date + (LEAST($6, EXTRACT(DAY FROM $7::date + INTERVAL '1 month'\n"
        "                                                - INTERVAL '1 day')::int) - 1),\n"
        "        $9, app_uid())\n"
        "RETURNING recurring_id, next_run_date",
        [ledger_id, kind, wallet_id, account_id, amount, day_of_month, start_month.replace(day=1),
         end_month.replace(day=1) if end_month else None, description],
    ).fetchone()
    return dict(row)


def list_recurring_rules(cur: psycopg.Cursor, ledger_id: int) -> list[dict]:
    return cur.execute(
        "SELECT r.recurring_id, r.entry_kind AS kind, r.wallet_account_id AS wallet_id, w.name AS wallet,\n"
        "       r.category_account_id AS account_id, c.name AS account, r.amount, r.day_of_month,\n"
        "       r.start_month, r.end_month, r.next_run_date, r.description, r.is_active\n"
        "FROM recurring_rule r\n"
        "JOIN account w ON w.account_id = r.wallet_account_id\n"
        "JOIN account c ON c.account_id = r.category_account_id\n"
        "WHERE r.ledger_id = $1\n"
        "ORDER BY r.is_active DESC, r.next_run_date, r.recurring_id",
        [ledger_id],
    ).fetchall()


def deactivate_recurring_rule(cur: psycopg.Cursor, ledger_id: int, recurring_id: int) -> None:
    row = cur.execute(
        "UPDATE recurring_rule SET is_active = false WHERE recurring_id = $1 AND ledger_id = $2 RETURNING 1",
        [recurring_id, ledger_id]).fetchone()
    if row is None:
        visible = cur.execute("SELECT 1 FROM recurring_rule WHERE recurring_id = $1 AND ledger_id = $2",
                              [recurring_id, ledger_id]).fetchone()
        if visible is None:
            raise NotFound("정기 거래 규칙을 찾을 수 없습니다")
        raise PermissionDenied()


# --- FUNC-32: 실행기 (moa_batch) ----------------------------------------------------------
@dataclass
class RunResult:
    run_date: date
    created: int = 0
    skipped: int = 0
    failed: int = 0
    entries: list[dict] = field(default_factory=list)
    failures: list[dict] = field(default_factory=list)

    def as_dict(self) -> dict:
        return asdict(self)

    def summary(self) -> str:
        made = ", ".join(f"#{e['entry_id']} {e['description'] or ''}".rstrip() for e in self.entries)
        return (f"{self.run_date} 정기 거래: 생성 {self.created} · 건너뜀 {self.skipped} · 실패 {self.failed}"
                + (f"  ({made})" if made else ""))


MAX_CATCH_UP = 120          # 한 규칙에서 한 번에 따라잡는 최대 달 수 (무한 반복 방지)


def _run_one(conn: psycopg.Connection, recurring_id: int, run_date: date, result: RunResult) -> bool:
    """규칙 하나의 한 회차. 반환: 같은 규칙에 밀린 회차가 더 있으면 True."""
    with db.transaction(conn, None) as cur:
        rule = cur.execute(                                                           # QRY-37
            "SELECT recurring_id, ledger_id, entry_kind, wallet_account_id, category_account_id,\n"
            "       amount, next_run_date, description, created_by\n"
            "FROM recurring_rule\n"
            "WHERE recurring_id = $1 AND is_active AND next_run_date <= $2\n"
            "FOR UPDATE SKIP LOCKED",
            [recurring_id, run_date],
        ).fetchone()
        if rule is None:            # 다른 실행기가 잡고 있거나, 이미 처리돼 날짜가 넘어감
            return False
        entry = cur.execute(                                                          # QRY-38
            "INSERT INTO journal_entry (ledger_id, entry_date, entry_kind, description, recurring_id, created_by)\n"
            "VALUES ($1, $2, $3, $4, $5, $6)\n"
            "ON CONFLICT ON CONSTRAINT uq_entry_recurring DO NOTHING\n"
            "RETURNING entry_id",
            [rule["ledger_id"], rule["next_run_date"], rule["entry_kind"], rule["description"],
             recurring_id, rule["created_by"]],
        ).fetchone()
        if entry is None:
            result.skipped += 1
        else:
            lines = build_lines(rule["entry_kind"], rule["wallet_account_id"],
                                [(rule["category_account_id"], rule["amount"])])      # 지갑 라인이 먼저
            cur.execute(                                                              # QRY-16
                "INSERT INTO journal_line (entry_id, ledger_id, line_no, account_id, debit, credit)\n"
                "SELECT $1, $2, t.ord, t.account_id, t.debit, t.credit\n"
                "FROM unnest($3::bigint[], $4::bigint[], $5::bigint[])\n"
                "     WITH ORDINALITY AS t(account_id, debit, credit, ord)\n"
                "ORDER BY t.ord",
                [entry["entry_id"], rule["ledger_id"], [x.account_id for x in lines],
                 [x.debit for x in lines], [x.credit for x in lines]],
            )
        nxt = cur.execute(                                                            # QRY-39
            "UPDATE recurring_rule\n"
            "SET next_run_date =\n"
            "        (date_trunc('month', next_run_date) + INTERVAL '1 month')::date\n"
            "        + (LEAST(day_of_month,\n"
            "                 EXTRACT(DAY FROM date_trunc('month', next_run_date)\n"
            "                                  + INTERVAL '2 month' - INTERVAL '1 day')::int) - 1),\n"
            "    is_active = CASE\n"
            "        WHEN end_month IS NOT NULL\n"
            "         AND date_trunc('month', next_run_date) + INTERVAL '1 month' > end_month\n"
            "        THEN false ELSE is_active END\n"
            "WHERE recurring_id = $1\n"
            "RETURNING next_run_date, is_active",
            [recurring_id],
        ).fetchone()
    # COMMIT 뒤에 결과에 반영
    if entry is not None:
        result.created += 1
        result.entries.append({"rule": recurring_id, "description": rule["description"],
                               "entry_id": entry["entry_id"], "date": rule["next_run_date"]})
    return nxt["is_active"] and nxt["next_run_date"] <= run_date


def run_recurring_rules(conn: psycopg.Connection, run_date: date) -> RunResult:
    """FUNC-32. conn은 moa_batch 연결. 잔액 부족 등으로 실패한 규칙은 그 회차만 롤백하고 다음 실행 때 재시도."""
    result = RunResult(run_date)
    with db.transaction(conn, None, read_only=True) as cur:                          # QRY-36
        ids = [r["recurring_id"] for r in cur.execute(
            "SELECT recurring_id\n"
            "FROM recurring_rule\n"
            "WHERE is_active AND next_run_date <= $1\n"
            "ORDER BY next_run_date, recurring_id",
            [run_date],
        ).fetchall()]
    for rid in ids:
        for _ in range(MAX_CATCH_UP):
            try:
                more = _run_one(conn, rid, run_date, result)
            except AppError as e:
                result.failed += 1
                result.failures.append({"rule": rid, "error": e.code, "message": e.message})
                log.warning("정기 거래 규칙 %s 실패: %s %s", rid, e.code, e.message)
                break
            if not more:
                break
    return result
