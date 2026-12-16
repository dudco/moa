"""가계부·구성원 서비스 (FEAT-02, FUNC-05 ~ FUNC-09).

권한 판정은 RLS가 한다. 앱은 0행·RLS 거부를 사용자에게 알맞은 오류로 바꾸기만 한다.
"""

from __future__ import annotations

import psycopg

from ..errors import NotFound, PermissionDenied, UserNotFound


def create_ledger(cur: psycopg.Cursor, name: str) -> int:
    """FUNC-05: 보안 함수 1회 호출 = 가계부 + OWNER 구성원 + 기초 순자산(자본) 계정 (QRY-05)."""
    return cur.execute("SELECT create_ledger($1) AS ledger_id", [name]).fetchone()["ledger_id"]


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


def list_members(cur: psycopg.Cursor, ledger_id: int) -> list[dict]:
    """설정 › 구성원 화면용 (RLS: 구성원만 조회)."""
    return cur.execute(
        "SELECT m.user_id, u.email, u.display_name, m.role, m.joined_at\n"
        "FROM ledger_member m\n"
        "JOIN app_user u ON u.user_id = m.user_id\n"
        "WHERE m.ledger_id = $1\n"
        "ORDER BY CASE m.role WHEN 'OWNER' THEN 0 WHEN 'EDITOR' THEN 1 ELSE 2 END, m.joined_at",
        [ledger_id],
    ).fetchall()


def add_member(cur: psycopg.Cursor, ledger_id: int, email: str, role: str) -> int:
    """FUNC-06 (QRY-06). RLS 거부 → PermissionDenied, 0행 → UserNotFound, 23505 → AlreadyMember."""
    row = cur.execute(
        "INSERT INTO ledger_member (ledger_id, user_id, role)\n"
        "SELECT $1, u.user_id, $3\n"
        "FROM app_user u\n"
        "WHERE lower(u.email) = lower($2)\n"
        "RETURNING user_id",
        [ledger_id, email, role],
    ).fetchone()
    if row is None:
        raise UserNotFound(f"가입되지 않은 이메일입니다 ({email})")
    return row["user_id"]


def _explain_no_rows(cur: psycopg.Cursor, ledger_id: int, member_user_id: int, my_role: str) -> Exception:
    """QRY-07/08이 0행일 때 이유: 구성원이 아님(404) / 내가 OWNER가 아님(403) / 대상이 OWNER(403)."""
    target = cur.execute(
        "SELECT role FROM ledger_member WHERE ledger_id = $1 AND user_id = $2",
        [ledger_id, member_user_id],
    ).fetchone()
    if target is None:
        return NotFound("이 가계부의 구성원이 아닙니다")
    if my_role != "OWNER":
        return PermissionDenied()
    return PermissionDenied("소유자의 역할은 바꾸거나 제외할 수 없습니다")


def update_member_role(cur: psycopg.Cursor, ledger_id: int, member_user_id: int, role: str,
                       my_role: str) -> str:
    """FUNC-07 (QRY-07)."""
    row = cur.execute(
        "UPDATE ledger_member\n"
        "SET role = $3\n"
        "WHERE ledger_id = $1 AND user_id = $2\n"
        "RETURNING role",
        [ledger_id, member_user_id, role],
    ).fetchone()
    if row is None:
        raise _explain_no_rows(cur, ledger_id, member_user_id, my_role)
    return row["role"]


def remove_member(cur: psycopg.Cursor, ledger_id: int, member_user_id: int, my_role: str) -> None:
    """FUNC-08 (QRY-08). 그 사람이 만든 전표는 그대로 남는다."""
    row = cur.execute(
        "DELETE FROM ledger_member\n"
        "WHERE ledger_id = $1 AND user_id = $2\n"
        "RETURNING user_id",
        [ledger_id, member_user_id],
    ).fetchone()
    if row is None:
        raise _explain_no_rows(cur, ledger_id, member_user_id, my_role)
