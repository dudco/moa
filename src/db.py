"""DB 접속 모듈 (FUNC-03).

계정별 연결 풀(moa_app · moa_batch · moa_audit)과 transaction() 헬퍼.
명세서 Query 시트의 `$1` SQL을 그대로 실행하도록 RawCursor를 쓴다
(같은 SQL이 반복되면 psycopg가 서버 측 Prepared Statement로 바꾼다).
"""

from __future__ import annotations

from collections.abc import Iterator
import threading
from contextlib import contextmanager
from typing import Literal

import psycopg
from psycopg import IsolationLevel, RawCursor
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool, PoolTimeout

from .config import get_settings
from .errors import Busy, from_db_error

Role = Literal["app", "batch", "audit"]
Isolation = Literal["read committed", "repeatable read", "serializable"]

_ISOLATION = {
    "read committed": IsolationLevel.READ_COMMITTED,
    "repeatable read": IsolationLevel.REPEATABLE_READ,
    "serializable": IsolationLevel.SERIALIZABLE,
}
_pools: dict[Role, ConnectionPool] = {}
_pools_lock = threading.Lock()      # 여러 스레드가 동시에 처음 connect()해도 풀은 하나씩


POOL_SIZE = {"app": 10, "batch": 2, "audit": 2}
POOL_TIMEOUT = 5.0                                 # 연결을 기다리는 최대 초


def open_pools() -> None:
    with _pools_lock:
        _open_pools()


def _open_pools() -> None:
    s = get_settings()
    for role, url in (("app", s.app_url), ("batch", s.batch_url), ("audit", s.audit_url)):
        if role not in _pools:
            _pools[role] = ConnectionPool(
                url, min_size=1, max_size=POOL_SIZE[role], open=True, timeout=POOL_TIMEOUT,
                kwargs={"cursor_factory": RawCursor, "row_factory": dict_row, "autocommit": False},
                check=ConnectionPool.check_connection,   # 끊긴 연결(pg_terminate_backend 등)은 버리고 새로
                name=f"moa_{role}",
            )


def close_pools() -> None:
    with _pools_lock:
        while _pools:
            _, pool = _pools.popitem()
            pool.close()


@contextmanager
def connect(role: Role = "app") -> Iterator[psycopg.Connection]:
    """풀에서 연결 하나를 빌린다. API 요청 하나 = 연결 하나 (api/deps.py get_conn)."""
    if role not in _pools:
        open_pools()
    try:
        with _pools[role].connection() as conn:
            yield conn
    except PoolTimeout as e:                       # 풀이 모두 사용 중 → 503 BUSY (Retry-After)
        raise Busy(detail={"db": str(e)}) from e


@contextmanager
def transaction(conn: psycopg.Connection, user_id: int | None, *,
                read_only: bool = False,
                isolation: Isolation = "read committed") -> Iterator[psycopg.Cursor]:
    """BEGIN → set_config('app.user_id') → SET LOCAL lock_timeout '3s' → 블록 → COMMIT/ROLLBACK.

    블록에서 psycopg 오류가 나면 ROLLBACK된 뒤 앱 예외(errors.py)로 바꿔 다시 던진다.
    user_id가 None이면 세션 사용자 없이 실행한다(가입·로그인). 이때 RLS 테이블은 0행.
    """
    try:
        if conn.info.transaction_status != psycopg.pq.TransactionStatus.IDLE:
            conn.rollback()
        conn.isolation_level = _ISOLATION[isolation]
        conn.read_only = read_only
        with conn.transaction():
            cur = conn.cursor()
            if user_id is not None:
                cur.execute("SELECT set_config('app.user_id', $1, true)", [str(user_id)])  # QRY-03
            cur.execute("SET LOCAL lock_timeout = '3s'")
            yield cur
    except psycopg.Error as e:
        raise from_db_error(e) from e
