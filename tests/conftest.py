"""pytest 공용 픽스처.

실행 전에 DB가 떠 있어야 한다 (docker compose up -d db). 접속 정보는 MOA_APP_URL 등 환경변수,
없으면 .env.example 기본값(localhost:5432). DB에 연결할 수 없으면 DB 테스트는 건너뛴다.
시드(0003_seed.sql)가 들어간 DB를 전제로 하고, 테스트는 시드 데이터를 바꾸지 않거나(롤백되는 실패 시도)
새 사용자처럼 겹치지 않는 데이터만 만든다.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Iterator

import psycopg
import pytest
from fastapi.testclient import TestClient

from src import db
from src.config import get_settings

PASSWORD = "moa1234!"
JIMIN, SEOJUN, HANEUL, MINHO, ADMIN = (
    "jimin@example.com", "seojun@example.com", "haneul@example.com", "minho@example.com", "admin@moa.local")


@pytest.fixture(scope="session", autouse=True)
def _require_db() -> Iterator[None]:
    try:
        psycopg.connect(get_settings().app_url, connect_timeout=3).close()
    except psycopg.OperationalError as e:
        pytest.skip(f"DB에 연결할 수 없습니다 (docker compose up -d db): {e}", allow_module_level=True)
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
def app_conn() -> Iterator[psycopg.Connection]:
    """moa_app 직접 연결 (앱을 거치지 않는 DB 검증용)."""
    with db.connect("app") as conn:
        yield conn
