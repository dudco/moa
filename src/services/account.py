"""계정과목·지갑 서비스 (FEAT-03, FUNC-10 ~ FUNC-14).

지갑 = 잔액(balance)을 가진 자산(현금·통장·적금) 또는 부채(카드) 계정.
분류 계정 = 수익·비용 계정 2단계 트리 (시스템 계정 + 가계부 전용 계정).
"""

from __future__ import annotations

from datetime import date

import psycopg

from ..errors import NotFound, PermissionDenied
from .journal import post_entry
from .ledger_rules import build_lines

WALLET_TYPES = {"CASH": "ASSET", "BANK": "ASSET", "SAVINGS": "ASSET", "CARD": "LIABILITY"}

_INSERT_ACCOUNT = (                                                                   # QRY-10
    "INSERT INTO account (ledger_id, parent_id, name, account_type, wallet_type, sort_order)\n"
    "VALUES ($1, $2, $3, $4, $5,\n"
    "        COALESCE((SELECT MAX(sort_order) + 1 FROM account\n"
    "                   WHERE ledger_id IS NOT DISTINCT FROM $1\n"
    "                     AND parent_id IS NOT DISTINCT FROM $2), 1))\n"
    "RETURNING account_id"
)


def create_wallet(cur: psycopg.Cursor, ledger_id: int, name: str, wallet_type: str,
                  opening_balance: int = 0, opening_date: date | None = None) -> dict:
    """FUNC-10: 한 트랜잭션에서 지갑 계정 INSERT → 기초 잔액이 있으면 OPENING 전표(FUNC-18의 post_entry).

    카드는 부채라서 기초 잔액(갚을 금액)이 차변 자본 / 대변 카드가 된다.
    """
    account_type = WALLET_TYPES[wallet_type]
    account_id = cur.execute(_INSERT_ACCOUNT, [ledger_id, None, name, account_type, wallet_type]
                             ).fetchone()["account_id"]
    opening_entry_id = None
    if opening_balance:
        equity_id = cur.execute(
            "SELECT account_id FROM account WHERE ledger_id = $1 AND account_type = 'EQUITY'", [ledger_id]
        ).fetchone()["account_id"]
        lines = build_lines("OPENING", account_id, [(equity_id, opening_balance)],
                            liability=account_type == "LIABILITY")
        result, _ = post_entry(cur, ledger_id, "OPENING", lines, opening_date or date.today(),
                               description=f"{name} 기초 잔액")
        opening_entry_id = result.entry_id
    balance = cur.execute("SELECT balance FROM account WHERE account_id = $1", [account_id]).fetchone()["balance"]
    return {"account_id": account_id, "account_type": account_type, "balance": balance,
            "opening_entry_id": opening_entry_id}


def list_wallets(cur: psycopg.Cursor, ledger_id: int, month: date) -> dict:
    """FUNC-11: 지갑별 잔액·이번 달 증감·순자산 (QRY-11)."""
    rows = cur.execute(
        "SELECT a.account_id, a.name, a.account_type, a.wallet_type, a.balance, a.is_active,\n"
        "       COALESCE(f.month_increase, 0) AS month_increase,\n"
        "       COALESCE(f.month_decrease, 0) AS month_decrease,\n"
        "       SUM(CASE a.account_type WHEN 'ASSET' THEN a.balance ELSE -a.balance END)\n"
        "           FILTER (WHERE a.is_active) OVER ()        AS net_worth\n"
        "FROM account a\n"
        "LEFT JOIN LATERAL (\n"
        "    SELECT SUM(CASE a.normal_side WHEN 'D' THEN l.debit  ELSE l.credit END) AS month_increase,\n"
        "           SUM(CASE a.normal_side WHEN 'D' THEN l.credit ELSE l.debit  END) AS month_decrease\n"
        "    FROM journal_line l\n"
        "    JOIN journal_entry e ON e.entry_id = l.entry_id\n"
        "    WHERE l.account_id = a.account_id\n"
        "      AND e.entry_date >= $2 AND e.entry_date < ($2::date + INTERVAL '1 month')\n"
        ") f ON true\n"
        "WHERE a.ledger_id = $1 AND a.wallet_type IS NOT NULL\n"
        "ORDER BY a.sort_order, a.account_id",
        [ledger_id, month.replace(day=1)],
    ).fetchall()
    net_worth = int(rows[0]["net_worth"] or 0) if rows else 0
    wallets = [{k: v for k, v in r.items() if k != "net_worth"} for r in rows]
    return {"wallets": wallets, "net_worth": net_worth}


def create_category(cur: psycopg.Cursor, ledger_id: int | None, name: str, account_type: str,
                    parent_id: int | None = None) -> int:
    """FUNC-12 (가계부 전용) · FUNC-15 (ledger_id None = 시스템 계정, ADMIN만 — RLS가 판정). QRY-10."""
    return cur.execute(_INSERT_ACCOUNT, [ledger_id, parent_id, name, account_type, None]).fetchone()["account_id"]


def list_categories(cur: psycopg.Cursor, ledger_id: int, account_type: str) -> list[dict]:
    """FUNC-13: 시스템 + 가계부 전용 수익·비용 계정 트리 (QRY-12)."""
    rows = cur.execute(
        "SELECT p.account_id AS top_id, p.name AS top_name, (p.ledger_id IS NULL) AS top_is_system,\n"
        "       c.account_id AS sub_id, c.name AS sub_name, (c.ledger_id IS NULL) AS sub_is_system\n"
        "FROM account p\n"
        "LEFT JOIN account c\n"
        "       ON c.parent_id = p.account_id AND c.is_active\n"
        "      AND (c.ledger_id IS NULL OR c.ledger_id = $1)\n"
        "WHERE p.parent_id IS NULL AND p.is_active\n"
        "  AND (p.ledger_id IS NULL OR p.ledger_id = $1)\n"
        "  AND p.account_type = $2\n"
        "ORDER BY p.sort_order, p.account_id, c.sort_order, c.account_id",
        [ledger_id, account_type],
    ).fetchall()
    tree: dict[int, dict] = {}
    for r in rows:
        node = tree.setdefault(r["top_id"], {"account_id": r["top_id"], "name": r["top_name"],
                                             "is_system": r["top_is_system"], "children": []})
        if r["sub_id"] is not None:
            node["children"].append({"account_id": r["sub_id"], "name": r["sub_name"],
                                     "is_system": r["sub_is_system"]})
    return list(tree.values())


def deactivate_account(cur: psycopg.Cursor, ledger_id: int | None, account_id: int, my_role: str | None) -> None:
    """FUNC-14 (QRY-13). 0행 → 없는 계정(404) 또는 권한 없음(403).

    my_role: 가계부 라우트면 내 역할, 관리자 라우트(시스템 계정)면 None.
    """
    row = cur.execute(
        "UPDATE account\n"
        "SET is_active = false\n"
        "WHERE account_id = $1\n"
        "  AND ledger_id IS NOT DISTINCT FROM $2\n"
        "RETURNING account_id",
        [account_id, ledger_id],
    ).fetchone()
    if row is not None:
        return
    visible = cur.execute(
        "SELECT account_type FROM account WHERE account_id = $1 AND ledger_id IS NOT DISTINCT FROM $2",
        [account_id, ledger_id],
    ).fetchone()
    if visible is None:
        raise NotFound("계정을 찾을 수 없습니다")
    if visible["account_type"] == "EQUITY":
        raise PermissionDenied("기초 순자산 계정은 비활성화할 수 없습니다")
    raise PermissionDenied()
