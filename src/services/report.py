"""보고서 (FEAT-10, FUNC-27 ~ FUNC-30, FUNC-34, FUNC-35).

get_report()가 REPEATABLE READ READ ONLY 트랜잭션 하나(statement_timeout 5s)에서 다섯 표를 만든다.
그래서 보고서 도중 다른 사람이 전표를 저장해도 다섯 표가 모두 같은 시점의 데이터다.
"""

from __future__ import annotations

import calendar
from datetime import date

import psycopg

from .. import db

TREND_MONTHS = 6        # 손익 추이: 보고서 달을 포함해 최근 6개월
STATEMENT_TIMEOUT = "5s"


def add_months(d: date, n: int) -> date:
    y, m = divmod(d.year * 12 + d.month - 1 + n, 12)
    return date(y, m + 1, 1)


def month_end(d: date) -> date:
    return d.replace(day=calendar.monthrange(d.year, d.month)[1])


def _num(v):
    return float(v) if v is not None else None


def get_pnl_trend(cur: psycopg.Cursor, ledger_id: int, from_month: date, to_month: date) -> list[dict]:
    """FUNC-27 (QRY-30): 월별 수익·비용·순이익·저축률·월 전체 예산."""
    rows = cur.execute(
        "WITH months AS (\n"
        "    SELECT generate_series($2::date, $3::date, INTERVAL '1 month')::date AS m\n"
        "), agg AS (\n"
        "    SELECT date_trunc('month', e.entry_date)::date                              AS m,\n"
        "           SUM(l.credit - l.debit) FILTER (WHERE a.account_type = 'REVENUE')    AS revenue,\n"
        "           SUM(l.debit - l.credit) FILTER (WHERE a.account_type = 'EXPENSE')    AS expense\n"
        "    FROM journal_entry e\n"
        "    JOIN journal_line l ON l.entry_id = e.entry_id\n"
        "    JOIN account a      ON a.account_id = l.account_id\n"
        "    WHERE e.ledger_id = $1\n"
        "      AND e.entry_date >= $2 AND e.entry_date < ($3::date + INTERVAL '1 month')\n"
        "      AND a.account_type IN ('REVENUE', 'EXPENSE')\n"
        "    GROUP BY 1\n"
        ")\n"
        "SELECT to_char(mo.m, 'YYYY-MM')                                 AS month,\n"
        "       COALESCE(g.revenue, 0)                                   AS revenue,\n"
        "       COALESCE(g.expense, 0)                                   AS expense,\n"
        "       COALESCE(g.revenue, 0) - COALESCE(g.expense, 0)          AS net_income,\n"
        "       ROUND(100.0 * (COALESCE(g.revenue, 0) - COALESCE(g.expense, 0))\n"
        "             / NULLIF(g.revenue, 0), 1)                         AS saving_rate_pct,\n"
        "       b.amount                                                 AS total_budget\n"
        "FROM months mo\n"
        "LEFT JOIN agg g    ON g.m = mo.m\n"
        "LEFT JOIN budget b ON b.ledger_id = $1 AND b.budget_month = mo.m AND b.account_id IS NULL\n"
        "ORDER BY mo.m",
        [ledger_id, from_month, to_month],
    ).fetchall()
    return [{**r, "revenue": int(r["revenue"]), "expense": int(r["expense"]),
             "net_income": int(r["net_income"]), "saving_rate_pct": _num(r["saving_rate_pct"])} for r in rows]


def get_expense_breakdown(cur: psycopg.Cursor, ledger_id: int, month: date) -> list[dict]:
    """FUNC-28 (QRY-31): 비용 대분류별 금액·건수·비중·전월 대비·순위."""
    rows = cur.execute(
        "WITH cur AS (\n"
        "    SELECT COALESCE(a.parent_id, a.account_id) AS top_id,\n"
        "           SUM(l.debit - l.credit) AS amt, COUNT(DISTINCT e.entry_id) AS cnt\n"
        "    FROM journal_entry e\n"
        "    JOIN journal_line l ON l.entry_id = e.entry_id\n"
        "    JOIN account a      ON a.account_id = l.account_id\n"
        "    WHERE e.ledger_id = $1 AND a.account_type = 'EXPENSE'\n"
        "      AND e.entry_date >= $2 AND e.entry_date < ($2::date + INTERVAL '1 month')\n"
        "    GROUP BY 1\n"
        "), prev AS (\n"
        "    SELECT COALESCE(a.parent_id, a.account_id) AS top_id, SUM(l.debit - l.credit) AS amt\n"
        "    FROM journal_entry e\n"
        "    JOIN journal_line l ON l.entry_id = e.entry_id\n"
        "    JOIN account a      ON a.account_id = l.account_id\n"
        "    WHERE e.ledger_id = $1 AND a.account_type = 'EXPENSE'\n"
        "      AND e.entry_date >= ($2::date - INTERVAL '1 month') AND e.entry_date < $2\n"
        "    GROUP BY 1\n"
        ")\n"
        "SELECT RANK() OVER (ORDER BY cur.amt DESC)              AS rank,\n"
        "       p.name                                           AS account_name,\n"
        "       cur.cnt,\n"
        "       cur.amt,\n"
        "       ROUND(100.0 * cur.amt / SUM(cur.amt) OVER (), 1) AS share_pct,\n"
        "       COALESCE(prev.amt, 0)                            AS prev_amt,\n"
        "       cur.amt - COALESCE(prev.amt, 0)                  AS diff\n"
        "FROM cur\n"
        "JOIN account p  ON p.account_id = cur.top_id\n"
        "LEFT JOIN prev  ON prev.top_id = cur.top_id\n"
        "WHERE cur.amt <> 0\n"
        "ORDER BY cur.amt DESC",
        [ledger_id, month],
    ).fetchall()
    return [{"rank": r["rank"], "account": r["account_name"], "entries": r["cnt"], "amount": int(r["amt"]),
             "share_pct": _num(r["share_pct"]), "prev_amount": int(r["prev_amt"]), "diff": int(r["diff"])}
            for r in rows]


def get_member_spending(cur: psycopg.Cursor, ledger_id: int, month: date) -> list[dict]:
    """FUNC-29 (QRY-32): 구성원별 지출 (지출 0건 구성원도). 원 전표 작성자 기준."""
    rows = cur.execute(
        "SELECT u.display_name, m.role,\n"
        "       COALESCE(x.cnt, 0)   AS cnt,\n"
        "       COALESCE(x.total, 0) AS total,\n"
        "       x.max_amount\n"
        "FROM ledger_member m\n"
        "JOIN app_user u ON u.user_id = m.user_id\n"
        "LEFT JOIN LATERAL (\n"
        "    SELECT COUNT(DISTINCT e.entry_id)  AS cnt,\n"
        "           SUM(l.debit - l.credit)     AS total,\n"
        "           MAX(l.debit)                AS max_amount\n"
        "    FROM journal_entry e\n"
        "    JOIN journal_line l ON l.entry_id = e.entry_id\n"
        "    JOIN account a      ON a.account_id = l.account_id\n"
        "    WHERE e.ledger_id = m.ledger_id AND e.created_by = m.user_id\n"
        "      AND a.account_type = 'EXPENSE'\n"
        "      AND e.entry_date >= $2 AND e.entry_date < ($2::date + INTERVAL '1 month')\n"
        ") x ON true\n"
        "WHERE m.ledger_id = $1\n"
        "ORDER BY total DESC",
        [ledger_id, month],
    ).fetchall()
    return [{"name": r["display_name"], "role": r["role"], "entries": r["cnt"], "total": int(r["total"]),
             "max_amount": r["max_amount"]} for r in rows]


def get_tag_spending(cur: psycopg.Cursor, ledger_id: int, from_date: date, to_date: date) -> list[dict]:
    """FUNC-30 (QRY-33): 태그별 지출."""
    rows = cur.execute(
        "SELECT g.name                    AS tag,\n"
        "       COUNT(DISTINCT e.entry_id) AS cnt,\n"
        "       SUM(l.debit - l.credit)   AS total,\n"
        "       MIN(e.entry_date)         AS first_date,\n"
        "       MAX(e.entry_date)         AS last_date\n"
        "FROM tag g\n"
        "JOIN entry_tag et   ON et.tag_id = g.tag_id\n"
        "JOIN journal_entry e ON e.entry_id = et.entry_id\n"
        "JOIN journal_line l  ON l.entry_id = e.entry_id\n"
        "JOIN account a       ON a.account_id = l.account_id\n"
        "WHERE g.ledger_id = $1 AND a.account_type = 'EXPENSE'\n"
        "  AND e.entry_date BETWEEN $2 AND $3\n"
        "GROUP BY g.tag_id, g.name\n"
        "ORDER BY total DESC",
        [ledger_id, from_date, to_date],
    ).fetchall()
    return [{"tag": r["tag"], "entries": r["cnt"], "total": int(r["total"]),
             "first_date": r["first_date"], "last_date": r["last_date"]} for r in rows]


def get_balance_sheet(cur: psycopg.Cursor, ledger_id: int, as_of: date) -> list[dict]:
    """FUNC-35 (QRY-34): 저장된 balance가 아니라 원장으로 기준일 잔액을 계산 (ROLLUP + GROUPING)."""
    rows = cur.execute(
        "SELECT CASE WHEN GROUPING(a.account_type) = 1 THEN '순자산 (자산 − 부채)'\n"
        "            WHEN GROUPING(a.account_id) = 1   THEN a.account_type || ' 합계'\n"
        "            ELSE a.name END                                             AS label,\n"
        "       CASE WHEN GROUPING(a.account_type) = 1\n"
        "            THEN SUM(l.debit - l.credit)\n"
        "            ELSE SUM(CASE a.normal_side WHEN 'D' THEN l.debit - l.credit\n"
        "                                        ELSE l.credit - l.debit END)\n"
        "       END                                                              AS amount\n"
        "FROM account a\n"
        "JOIN journal_line l  ON l.account_id = a.account_id\n"
        "JOIN journal_entry e ON e.entry_id = l.entry_id\n"
        "WHERE a.ledger_id = $1 AND a.wallet_type IS NOT NULL AND e.entry_date <= $2\n"
        "GROUP BY ROLLUP (a.account_type, (a.account_id, a.name))\n"
        "ORDER BY GROUPING(a.account_type), a.account_type, GROUPING(a.account_id), a.account_id",
        [ledger_id, as_of],
    ).fetchall()
    return [{"label": r["label"], "amount": int(r["amount"])} for r in rows]


def get_report(conn: psycopg.Connection, user_id: int, ledger_id: int, month: date) -> dict:
    """FUNC-34: 한 스냅샷에서 다섯 표. 5초를 넘으면 503 TIMEOUT(ReportTimeout)."""
    month = month.replace(day=1)
    trend_from = add_months(month, -(TREND_MONTHS - 1))
    as_of = month_end(month)
    with db.transaction(conn, user_id, read_only=True, isolation="repeatable read") as cur:
        cur.execute(f"SET LOCAL statement_timeout = '{STATEMENT_TIMEOUT}'")
        return {
            "month": month.strftime("%Y-%m"),
            "pnl_trend": get_pnl_trend(cur, ledger_id, trend_from, month),
            "expense_breakdown": get_expense_breakdown(cur, ledger_id, month),
            "members": get_member_spending(cur, ledger_id, month),
            # 태그는 손익 추이와 같은 기간(최근 6개월)으로 본다
            "tags": get_tag_spending(cur, ledger_id, trend_from, as_of),
            "balance_sheet": {"as_of": as_of, "rows": get_balance_sheet(cur, ledger_id, as_of)},
        }
