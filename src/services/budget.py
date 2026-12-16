"""예산 서비스 (FEAT-07). 3단계에서는 전표 저장 뒤 경고에 쓰는 QRY-29만, 나머지는 4단계."""

from __future__ import annotations

from datetime import date

import psycopg

# QRY-29 예산 집행 현황 (+ b.account_id: 경고 대상 고르기용)
_STATUS_SQL = """
WITH spent AS (
    SELECT COALESCE(a.parent_id, a.account_id) AS top_id,
           SUM(l.debit - l.credit)             AS spent
    FROM journal_entry e
    JOIN journal_line l ON l.entry_id = e.entry_id
    JOIN account a      ON a.account_id = l.account_id
    WHERE e.ledger_id = $1
      AND a.account_type = 'EXPENSE'
      AND e.entry_date >= $2 AND e.entry_date < ($2::date + INTERVAL '1 month')
    GROUP BY ROLLUP (COALESCE(a.parent_id, a.account_id))
)
SELECT b.budget_id, b.account_id,
       COALESCE(a.name, '월 전체')                              AS account_name,
       b.amount                                                 AS budget_amount,
       COALESCE(s.spent, 0)                                     AS spent,
       b.amount - COALESCE(s.spent, 0)                          AS remaining,
       ROUND(100.0 * COALESCE(s.spent, 0) / NULLIF(b.amount, 0), 1) AS used_pct,
       b.is_strict,
       CASE WHEN COALESCE(s.spent, 0) > b.amount                 THEN 'OVER'
            WHEN COALESCE(s.spent, 0) >= b.amount * b.alert_ratio THEN 'WARN'
            ELSE 'OK' END                                       AS status
FROM budget b
LEFT JOIN account a ON a.account_id = b.account_id
LEFT JOIN spent s   ON s.top_id IS NOT DISTINCT FROM b.account_id
WHERE b.ledger_id = $1 AND b.budget_month = $2
ORDER BY b.account_id NULLS FIRST
"""


def month_start(d: date) -> date:
    return d.replace(day=1)


def budget_status(cur: psycopg.Cursor, ledger_id: int, month: date) -> list[dict]:
    """FUNC-26의 조회 부분 (QRY-29)."""
    return cur.execute(_STATUS_SQL, [ledger_id, month_start(month)]).fetchall()


def warning_text(row: dict) -> str:
    """예: '생활·쇼핑 500,200 / 600,000원 (83.4%)'"""
    pct = row["used_pct"]
    pct_s = f"{pct:.1f}" if pct is not None else "-"
    return f"{row['account_name']} {row['spent']:,} / {row['budget_amount']:,}원 ({pct_s}%)"


def budget_warnings(cur: psycopg.Cursor, ledger_id: int, month: date, top_ids: set[int]) -> list[str]:
    """이번 전표가 건드린 비용 대분류(top_ids)와 월 전체 예산 중 WARN/OVER인 것."""
    if not top_ids:
        return []
    return [warning_text(r) for r in budget_status(cur, ledger_id, month)
            if r["status"] != "OK" and (r["account_id"] is None or r["account_id"] in top_ids)]
