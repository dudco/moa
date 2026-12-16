"""가계부 서비스 (FEAT-02). 2단계에서는 FUNC-09만, 나머지는 3단계."""

from __future__ import annotations

import psycopg


def list_ledgers(cur: psycopg.Cursor) -> list[dict]:
    """FUNC-09: 내 가계부 목록 (QRY-09)."""
    return cur.execute(
        "SELECT l.ledger_id, l.name, m.role,\n"
        "       (SELECT COUNT(*) FROM ledger_member m2\n"
        "         WHERE m2.ledger_id = l.ledger_id)          AS member_count,\n"
        "       (SELECT MAX(e.entry_date) FROM journal_entry e\n"
        "         WHERE e.ledger_id = l.ledger_id)           AS last_entry_date\n"
        "FROM ledger l\n"
        "JOIN ledger_member m ON m.ledger_id = l.ledger_id AND m.user_id = app_uid()\n"
        "ORDER BY l.created_at;"
    ).fetchall()
