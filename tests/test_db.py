"""FUNC-03 transaction()과 DB 오류 → 앱 예외 변환, FUNC-04 get_member_role.

앱 계정(moa_app)으로 직접 실행한다. 실패 시도는 모두 ROLLBACK되므로 시드 데이터는 바뀌지 않는다.
"""

from __future__ import annotations

import threading

import pytest

from src import db, errors
from src.services.auth import get_member_role


def _expense(cur, wallet: int, account: int, amount: int, day: str = "2026-11-08") -> int:
    """QRY-15 + QRY-16 (전표 헤더 + 라인 한 문장)."""
    eid = cur.execute(
        "INSERT INTO journal_entry (ledger_id, entry_date, entry_kind, merchant, created_by)\n"
        "VALUES (1, $1, 'EXPENSE', 'pytest', app_uid()) RETURNING entry_id",
        [day],
    ).fetchone()["entry_id"]
    cur.execute(
        "INSERT INTO journal_line (entry_id, ledger_id, line_no, account_id, debit, credit)\n"
        "SELECT $1, $2, t.ord, t.account_id, t.debit, t.credit\n"
        "FROM unnest($3::bigint[], $4::bigint[], $5::bigint[])\n"
        "     WITH ORDINALITY AS t(account_id, debit, credit, ord)\n"
        "ORDER BY t.ord",
        [eid, 1, [wallet, account], [0, amount], [amount, 0]],
    )
    return eid


class _Rollback(Exception):
    pass


def test_transaction_sets_session_user_and_resets_it(app_conn):
    with db.transaction(app_conn, 2, read_only=True) as cur:
        assert cur.execute("SELECT app_uid() AS u").fetchone()["u"] == 2
        assert cur.execute("SHOW lock_timeout").fetchone()["lock_timeout"] == "3s"
    with db.transaction(app_conn, None, read_only=True) as cur:   # 같은 연결, 다음 트랜잭션
        assert cur.execute("SELECT app_uid() AS u").fetchone()["u"] is None
        assert cur.execute("SELECT count(*) AS n FROM journal_entry").fetchone()["n"] == 0  # 기본 거부


def test_get_member_role(app_conn):
    with db.transaction(app_conn, 2, read_only=True) as cur:
        assert get_member_role(cur, 1) == "OWNER"
        assert get_member_role(cur, 2) is None
    with db.transaction(app_conn, 4, read_only=True) as cur:
        assert get_member_role(cur, 1) == "VIEWER"


def test_rls_denied_becomes_permission_denied(app_conn):
    with pytest.raises(errors.PermissionDenied) as ei:
        with db.transaction(app_conn, 4) as cur:   # 하늘(VIEWER)
            _expense(cur, 101, 12, 5000)
    assert ei.value.status == 403
    assert 'row-level security policy for table "journal_entry"' in ei.value.detail["db"]


def test_insufficient_balance(app_conn):
    with pytest.raises(errors.InsufficientBalance) as ei:
        with db.transaction(app_conn, 2) as cur:
            _expense(cur, 101, 12, 10**11)
    assert ei.value.status == 409 and ei.value.code == "INSUFFICIENT_BALANCE"
    assert ei.value.message.startswith("현금 지갑 잔액이 부족합니다 (현재 ")


def test_strict_budget(app_conn):
    with pytest.raises(errors.BudgetExceeded) as ei:
        with db.transaction(app_conn, 2) as cur:
            _expense(cur, 103, 24, 1_400_001)   # 문화·여가(엄격 1,400,000) — 카드는 잔액 제한 없음
    assert ei.value.message.startswith("엄격 예산 초과: 문화·여가")


def test_isolation_guard(app_conn):
    with pytest.raises(errors.IsolationGuard) as ei:
        with db.transaction(app_conn, 2, isolation="repeatable read") as cur:
            _expense(cur, 103, 12, 1000)
    assert ei.value.status == 500 and ei.value.code == "ISOLATION_GUARD"


def test_unbalanced_entry_fails_at_commit(app_conn):
    with pytest.raises(errors.Unbalanced) as ei:
        with db.transaction(app_conn, 2) as cur:
            eid = _expense(cur, 103, 12, 9000)
            cur.execute("INSERT INTO journal_line (entry_id, ledger_id, line_no, account_id, debit, credit)"
                        " VALUES ($1, 1, 3, 13, 1000, 0)", [eid])
    assert ei.value.code == "UNBALANCED_ENTRY"
    assert "차변 합계(10000)와 대변 합계(9000)가 다릅니다" in ei.value.message


def test_invalid_tag(app_conn):
    with pytest.raises(errors.InvalidTag):
        with db.transaction(app_conn, 2) as cur:
            cur.execute("INSERT INTO tag (ledger_id, name) VALUES (1, '이사 준비')")


def test_trigger_message_is_kept(app_conn):
    with pytest.raises(errors.ValidationFailed) as ei:
        with db.transaction(app_conn, 2) as cur:
            cur.execute("INSERT INTO account (ledger_id, parent_id, name, account_type) VALUES (1, 12, '분식', 'EXPENSE')")
    assert ei.value.message == "계정과목은 2단계까지만 만들 수 있습니다 (상위 계정: 외식)"


def test_lock_timeout_becomes_busy():
    """다른 트랜잭션이 잡은 행을 3초 넘게 기다리면 55P03 → 503 BUSY(Retry-After: 1)."""
    locked, release = threading.Event(), threading.Event()

    def holder():
        with db.connect() as conn, db.transaction(conn, 2) as cur:
            cur.execute("SELECT 1 FROM budget WHERE budget_id = 138 FOR UPDATE")
            locked.set()
            release.wait(10)

    t = threading.Thread(target=holder)
    t.start()
    try:
        assert locked.wait(5)
        with pytest.raises(errors.Busy) as ei:
            with db.connect() as conn, db.transaction(conn, 2) as cur:
                cur.execute("SELECT 1 FROM budget WHERE budget_id = 138 FOR UPDATE")
        assert ei.value.status == 503 and ei.value.headers == {"Retry-After": "1"}
    finally:
        release.set()
        t.join()


def test_connection_lost_becomes_db_unavailable():
    with pytest.raises(errors.DbUnavailable) as ei:
        with db.connect() as conn, db.transaction(conn, 2) as cur:
            cur.execute("SELECT pg_terminate_backend(pg_backend_pid())")
    assert ei.value.code == "DB_UNAVAILABLE"
    # 끊긴 연결은 풀이 버리고, 다음 요청은 정상
    with db.connect() as conn, db.transaction(conn, 2, read_only=True) as cur:
        assert cur.execute("SELECT 1 AS x").fetchone()["x"] == 1
