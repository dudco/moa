"""pytest 공용 픽스처.

테스트는 개발용 DB(moa)가 아니라 **테스트 전용 DB(moa_test)**에서 돈다 (docker/db/20-test-db.sh가 만든다).
세션 시작 때 moa_owner로 모든 테이블을 TRUNCATE하고 0003_seed.sql을 다시 넣으므로 매번 같은 시드에서 시작한다.
테스트끼리는 데이터를 공유하므로, 잔액·건수는 절댓값이 아니라 "요청 전후 차이"로 확인한다.

접속 정보: MOA_TEST_APP_URL · MOA_TEST_BATCH_URL · MOA_TEST_AUDIT_URL · MOA_TEST_OWNER_URL
(없으면 localhost:5432/moa_test + .env.example 기본 비밀번호). DB에 연결할 수 없으면 건너뛴다.
장애 주입 헤더(X-Moa-Fault 등)를 쓰기 위해 MOA_TEST_MODE=1로 앱을 만든다.
"""

from __future__ import annotations

import os
import pathlib
import uuid
from dataclasses import dataclass
from collections.abc import Callable, Iterator

import psycopg
import pytest
from fastapi.testclient import TestClient


def _test_url(role: str, pw: str) -> str:
    return os.environ.get(f"MOA_TEST_{role.upper()}_URL",
                          f"postgresql://moa_{role}:{pw}@localhost:5432/moa_test")


# 앱 설정보다 먼저: 앱이 moa_test에 붙고 테스트 헤더를 받도록
os.environ["MOA_APP_URL"] = _test_url("app", "app-dev")
os.environ["MOA_BATCH_URL"] = _test_url("batch", "batch-dev")
os.environ["MOA_AUDIT_URL"] = _test_url("audit", "audit-dev")
os.environ["MOA_TEST_MODE"] = "1"
os.environ["MOA_ENV"] = "dev"
OWNER_URL = _test_url("owner", "owner-dev")

from src import db  # noqa: E402
from src.config import get_settings  # noqa: E402

get_settings.cache_clear()

SEED = pathlib.Path(__file__).resolve().parents[1] / "migrations" / "0003_seed.sql"
_TABLES = ("entry_tag, tag, journal_line, journal_entry, budget, recurring_rule, "
           "account, ledger_member, ledger, app_user")


def reset_test_db() -> None:
    """moa_test를 시드 상태로 되돌린다 (TRUNCATE + 0003_seed.sql). psql 메타 명령(\\set)은 뺀다."""
    sql = "\n".join(line for line in SEED.read_text(encoding="utf-8").splitlines()
                    if not line.startswith("\\"))
    with psycopg.connect(OWNER_URL, autocommit=True) as conn:
        dbname = conn.execute("SELECT current_database()").fetchone()[0]
        assert dbname != "moa", "테스트가 개발용 DB(moa)를 지우려 합니다"
        conn.execute(f"TRUNCATE {_TABLES} RESTART IDENTITY")
        conn.execute(sql)

PASSWORD = "moa1234!"
JIMIN, SEOJUN, HANEUL, MINHO, ADMIN = (
    "jimin@example.com", "seojun@example.com", "haneul@example.com", "minho@example.com", "admin@moa.local")


@pytest.fixture(scope="session", autouse=True)
def _require_db() -> Iterator[None]:
    try:
        psycopg.connect(get_settings().app_url, connect_timeout=3).close()
    except psycopg.OperationalError as e:
        pytest.skip(f"테스트 DB에 연결할 수 없습니다 (docker compose up -d db, docker/db/20-test-db.sh): {e}",
                    allow_module_level=True)
    reset_test_db()
    db.open_pools()
    yield
    db.close_pools()


@pytest.fixture(scope="session")
def app():
    from src.main import app as fastapi_app
    return fastapi_app


@pytest.fixture
def client(app) -> Iterator[TestClient]:
    with TestClient(app) as c:
        yield c


@pytest.fixture
def make_client(app) -> Iterator[Callable[..., TestClient]]:
    """로그인한 TestClient를 사용자별로 만든다: make_client(JIMIN)."""
    clients: list[TestClient] = []

    def _make(email: str | None = None, password: str = PASSWORD) -> TestClient:
        c = TestClient(app)
        c.__enter__()
        clients.append(c)
        if email:
            r = c.post("/api/auth/signin", json={"email": email, "password": password})
            assert r.status_code == 200, r.text
        return c

    yield _make
    for c in clients:
        c.__exit__(None, None, None)


@pytest.fixture
def new_email() -> str:
    return f"t-{uuid.uuid4().hex[:12]}@example.com"


@pytest.fixture
def owner_conn() -> Iterator[psycopg.Connection]:
    """moa_owner 연결 (테스트 준비용: 예산 행 만들기 등). autocommit."""
    with psycopg.connect(OWNER_URL, autocommit=True) as conn:
        yield conn


@pytest.fixture
def app_conn() -> Iterator[psycopg.Connection]:
    """moa_app 직접 연결 (앱을 거치지 않는 DB 검증용)."""
    with db.connect("app") as conn:
        yield conn


SUPERUSER_URL = os.environ.get("MOA_TEST_SUPERUSER_URL",
                               "postgresql://postgres:postgres-dev@localhost:5432/moa_test")


@dataclass
class LedgerEnv:
    """테스트마다 새로 만드는 가계부: 지민 OWNER · 서준 EDITOR · 하늘 VIEWER, 지갑 3개."""
    id: int
    owner: TestClient
    editor: TestClient
    viewer: TestClient
    cash: int      # 현금 10,000
    bank: int      # 통장 1,000,000
    card: int      # 카드 0

    def url(self, path: str = "") -> str:
        return f"/api/ledgers/{self.id}{path}"


@pytest.fixture
def fresh_ledger(make_client) -> LedgerEnv:
    owner, editor, viewer = make_client(JIMIN), make_client(SEOJUN), make_client(HANEUL)
    r = owner.post("/api/ledgers", json={"name": f"테스트 {uuid.uuid4().hex[:6]}"})
    assert r.status_code == 201, r.text
    lid = r.json()["ledger_id"]
    for email, role in ((SEOJUN, "EDITOR"), (HANEUL, "VIEWER")):
        assert owner.post(f"/api/ledgers/{lid}/members", json={"email": email, "role": role}).status_code == 201
    ids = []
    for name, wtype, amount in (("현금", "CASH", 10_000), ("통장", "BANK", 1_000_000), ("카드", "CARD", 0)):
        r = owner.post(f"/api/ledgers/{lid}/wallets",
                       json={"name": name, "wallet_type": wtype, "opening_balance": amount,
                             "opening_date": "2026-11-01"})
        assert r.status_code == 201, r.text
        ids.append(r.json()["account_id"])
    return LedgerEnv(lid, owner, editor, viewer, *ids)


def balance(conn: psycopg.Connection, account_id: int) -> int:
    return conn.execute("SELECT balance FROM account WHERE account_id = %s", [account_id]).fetchone()[0]


def entry_count(conn: psycopg.Connection, ledger_id: int) -> int:
    return conn.execute("SELECT count(*) FROM journal_entry WHERE ledger_id = %s", [ledger_id]).fetchone()[0]
