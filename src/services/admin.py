"""관리자 기능 (FEAT-12, FUNC-15 · FUNC-33).

- 시스템 계정(ledger_id NULL) 추가·비활성화: moa_app 연결, ADMIN 여부는 RLS(is_admin())가 판정
- 정합성 점검: moa_audit 계정(RLS 우회·읽기 전용), REPEATABLE READ READ ONLY 한 스냅샷. 자동 보정은 하지 않는다.
"""

from __future__ import annotations

import psycopg

from .. import db
from .account import create_category


def create_system_category(cur: psycopg.Cursor, name: str, account_type: str, parent_id: int | None = None) -> int:
    """FUNC-15 (QRY-10, ledger_id NULL). ADMIN이 아니면 RLS가 거부(403)."""
    return create_category(cur, None, name, account_type, parent_id)


def is_admin(cur: psycopg.Cursor) -> bool:
    return bool(cur.execute("SELECT is_admin() AS a").fetchone()["a"])


def check_ledger_integrity(audit_conn: psycopg.Connection, ledger_id: int | None = None) -> dict:
    """FUNC-33: QRY-40 잔액 대조 · QRY-41 불균형 전표 · QRY-42 시산표."""
    with db.transaction(audit_conn, None, read_only=True, isolation="repeatable read") as cur:
        mismatches = cur.execute(
            "SELECT a.ledger_id, a.account_id, a.name,\n"
            "       a.balance                                                         AS stored_balance,\n"
            "       COALESCE(SUM(CASE a.normal_side WHEN 'D' THEN l.debit - l.credit\n"
            "                                       ELSE l.credit - l.debit END), 0)  AS ledger_balance,\n"
            "       a.balance - COALESCE(SUM(CASE a.normal_side WHEN 'D' THEN l.debit - l.credit\n"
            "                                                   ELSE l.credit - l.debit END), 0) AS diff\n"
            "FROM account a\n"
            "LEFT JOIN journal_line l ON l.account_id = a.account_id\n"
            "WHERE a.wallet_type IS NOT NULL\n"
            "  AND ($1::bigint IS NULL OR a.ledger_id = $1)\n"
            "GROUP BY a.account_id\n"
            "HAVING a.balance <> COALESCE(SUM(CASE a.normal_side WHEN 'D' THEN l.debit - l.credit\n"
            "                                                    ELSE l.credit - l.debit END), 0)\n"
            "ORDER BY a.ledger_id, a.account_id",
            [ledger_id],
        ).fetchall()
        unbalanced = cur.execute(
            "SELECT e.ledger_id, e.entry_id, e.entry_kind,\n"
            "       COUNT(l.line_id)              AS line_count,\n"
            "       COALESCE(SUM(l.debit), 0)     AS debit_total,\n"
            "       COALESCE(SUM(l.credit), 0)    AS credit_total\n"
            "FROM journal_entry e\n"
            "LEFT JOIN journal_line l ON l.entry_id = e.entry_id\n"
            "WHERE ($1::bigint IS NULL OR e.ledger_id = $1)\n"
            "GROUP BY e.entry_id\n"
            "HAVING COUNT(l.line_id) < 2\n"
            "    OR COALESCE(SUM(l.debit), 0) <> COALESCE(SUM(l.credit), 0)\n"
            "ORDER BY e.entry_id",
            [ledger_id],
        ).fetchall()
        trial = cur.execute(
            "SELECT CASE WHEN GROUPING(l.ledger_id) = 1 THEN '전체'\n"
            "            ELSE l.ledger_id::text END                          AS ledger,\n"
            "       CASE WHEN GROUPING(a.account_type) = 1 THEN '합계'\n"
            "            ELSE a.account_type END                             AS account_type,\n"
            "       SUM(l.debit)                                             AS debit_total,\n"
            "       SUM(l.credit)                                            AS credit_total,\n"
            "       SUM(l.debit) - SUM(l.credit)                             AS diff\n"
            "FROM journal_line l\n"
            "JOIN account a ON a.account_id = l.account_id\n"
            "WHERE ($1::bigint IS NULL OR l.ledger_id = $1)\n"
            "GROUP BY ROLLUP (l.ledger_id, a.account_type)\n"
            "ORDER BY GROUPING(l.ledger_id), l.ledger_id, GROUPING(a.account_type), a.account_type",
            [ledger_id],
        ).fetchall()
    return {
        "balance_mismatches": [{"ledger_id": r["ledger_id"], "account_id": r["account_id"], "name": r["name"],
                                "stored": int(r["stored_balance"]), "ledger_sum": int(r["ledger_balance"]),
                                "diff": int(r["diff"])} for r in mismatches],
        "unbalanced_entries": [{"ledger_id": r["ledger_id"], "entry_id": r["entry_id"], "kind": r["entry_kind"],
                                "line_count": r["line_count"], "debit_total": int(r["debit_total"]),
                                "credit_total": int(r["credit_total"])} for r in unbalanced],
        "trial_balance": [{"ledger": r["ledger"], "type": r["account_type"], "debit_total": int(r["debit_total"]),
                           "credit_total": int(r["credit_total"]), "diff": int(r["diff"])} for r in trial],
    }
