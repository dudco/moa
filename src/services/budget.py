"""예산 서비스 (FEAT-08·09, FUNC-24 ~ FUNC-26) + 전표 저장 뒤 예산 경고."""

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
       b.is_strict, b.alert_ratio,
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


def set_budget(cur: psycopg.Cursor, ledger_id: int, month: date, account_id: int | None, amount: int,
               alert_ratio: float = 0.8, is_strict: bool = False) -> tuple[int, bool]:
    """FUNC-24 (QRY-27 upsert). OWNER 여부는 RLS, 대분류 여부는 트리거, 비용 계정 여부는 복합 FK가 판정."""
    row = cur.execute(
        "INSERT INTO budget (ledger_id, budget_month, account_id, amount, alert_ratio, is_strict, created_by)\n"
        "VALUES ($1, $2, $3, $4, $5, $6, app_uid())\n"
        "ON CONFLICT ON CONSTRAINT uq_budget_month\n"
        "DO UPDATE SET amount      = EXCLUDED.amount,\n"
        "              alert_ratio = EXCLUDED.alert_ratio,\n"
        "              is_strict   = EXCLUDED.is_strict,\n"
        "              updated_at  = now()\n"
        "RETURNING budget_id, (xmax = 0) AS inserted",
        [ledger_id, month_start(month), account_id, amount, alert_ratio, is_strict],
    ).fetchone()
    return row["budget_id"], row["inserted"]


def copy_budgets(cur: psycopg.Cursor, ledger_id: int, from_month: date, to_month: date) -> int:
    """FUNC-25 (QRY-28). 이미 있는 분류는 건너뛰어 두 번·동시에 실행해도 중복이 없다."""
    rows = cur.execute(
        "INSERT INTO budget (ledger_id, budget_month, account_id, amount, alert_ratio, is_strict, created_by)\n"
        "SELECT b.ledger_id, $3, b.account_id, b.amount, b.alert_ratio, b.is_strict, app_uid()\n"
        "FROM budget b\n"
        "WHERE b.ledger_id = $1 AND b.budget_month = $2\n"
        "ON CONFLICT ON CONSTRAINT uq_budget_month DO NOTHING\n"
        "RETURNING budget_id, account_id",
        [ledger_id, month_start(from_month), month_start(to_month)],
    ).fetchall()
    return len(rows)


def get_budget_status(cur: psycopg.Cursor, ledger_id: int, month: date) -> list[dict]:
    """FUNC-26: 화면용 이름으로 (QRY-29)."""
    return [{"budget_id": r["budget_id"], "account_id": r["account_id"], "account": r["account_name"],
             "budget": r["budget_amount"], "spent": int(r["spent"]), "remaining": int(r["remaining"]),
             "used_pct": float(r["used_pct"]) if r["used_pct"] is not None else None,
             "is_strict": r["is_strict"], "alert_ratio": float(r["alert_ratio"]), "status": r["status"]}
            for r in budget_status(cur, ledger_id, month)]
