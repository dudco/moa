"""FEAT-01 인증과 세션 (TEST-01, TEST-29 일부, TEST-30)."""

from __future__ import annotations

import psycopg
import pytest

from src import db

from .conftest import HANEUL, JIMIN, MINHO, PASSWORD


def test_signup_stores_argon2id_and_app_cannot_read_hash(client, new_email, app_conn):
    """TEST-01: 가입 201, 해시는 $argon2id$, moa_app은 password_hash 컬럼을 못 읽는다."""
    r = client.post("/api/auth/signup", json={"email": new_email, "password": "abcd1234", "display_name": "테스트"})
    assert r.status_code == 201, r.text
    assert r.json()["display_name"] == "테스트"

    with db.transaction(app_conn, None) as cur:
        row = cur.execute("SELECT password_hash FROM auth_password_hash($1)", [new_email]).fetchone()
    assert row["password_hash"].startswith("$argon2id$")

    with pytest.raises(psycopg.errors.InsufficientPrivilege, match="permission denied for table app_user"):
        with app_conn.transaction():
            app_conn.execute("SELECT password_hash FROM app_user")


def test_signup_duplicate_email_ignores_case(client, new_email):
    body = {"email": new_email, "password": "abcd1234", "display_name": "테스트"}
    assert client.post("/api/auth/signup", json=body).status_code == 201
    r = client.post("/api/auth/signup", json={**body, "email": new_email.upper()})
    assert r.status_code == 409
    assert r.json() == {"error": "EMAIL_TAKEN", "message": "이미 가입된 이메일입니다",
                        "detail": {"db": r.json()["detail"]["db"]}}


def test_signup_short_password_is_422(client, new_email):
    r = client.post("/api/auth/signup", json={"email": new_email, "password": "abc", "display_name": "x"})
    assert r.status_code == 422
    body = r.json()
    assert body["error"] == "VALIDATION_ERROR" and body["message"] == "입력값을 확인하세요"
    assert body["detail"] == [{"field": "password", "message": "String should have at least 8 characters"}]


@pytest.mark.parametrize("email,password", [(JIMIN, "wrong-password"), ("nobody@example.com", PASSWORD)])
def test_signin_failure_is_same_401(client, email, password):
    r = client.post("/api/auth/signin", json={"email": email, "password": password})
    assert r.status_code == 401
    assert r.json()["error"] == "SIGNIN_FAILED"
    assert r.json()["message"] == "이메일 또는 비밀번호가 틀립니다"


def test_signin_email_is_case_insensitive(client):
    r = client.post("/api/auth/signin", json={"email": "JIMIN@Example.com", "password": PASSWORD})
    assert r.status_code == 200
    assert r.json() == {"user_id": 2, "display_name": "김지민", "system_role": "USER"}


def test_no_cookie_is_401(client):
    r = client.get("/api/ledgers")
    assert r.status_code == 401
    assert r.json() == {"error": "NOT_AUTHENTICATED", "message": "로그인이 필요합니다", "detail": None}


def test_session_cookie_tamper_and_signout(make_client):
    """TEST-30: 쿠키 속성, 변조 쿠키 401, 로그아웃 204 → 401, 로그아웃 전에 복사한 쿠키는 만료까지 유효."""
    c = make_client()
    r = c.post("/api/auth/signin", json={"email": JIMIN, "password": PASSWORD})
    set_cookie = r.headers["set-cookie"].lower()
    assert "moa_session=" in set_cookie
    assert "httponly" in set_cookie and "samesite=lax" in set_cookie and "max-age=604800" in set_cookie
    copied = c.cookies.get("moa_session")
    assert c.get("/api/ledgers").status_code == 200

    tampered = make_client()
    # 마지막 글자는 base64 패딩 비트만 바뀔 수 있어(같은 바이트) 첫 글자(페이로드)를 바꾼다
    tampered.cookies.set("moa_session", ("A" if copied[0] != "A" else "B") + copied[1:])
    assert tampered.get("/api/ledgers").status_code == 401

    assert c.post("/api/auth/signout").status_code == 204
    assert c.get("/api/ledgers").status_code == 401

    replay = make_client()
    replay.cookies.set("moa_session", copied)
    assert replay.get("/api/ledgers").status_code == 200  # 알려진 한계 (시나리오 4.1)


def test_form_post_is_rejected(client):
    """CSRF 대책: JSON이 아닌 본문은 415."""
    r = client.post("/api/auth/signin", data={"email": JIMIN, "password": PASSWORD})
    assert r.status_code == 415
    assert r.json()["error"] == "UNSUPPORTED_MEDIA_TYPE"


def test_list_ledgers_shows_only_my_ledgers(make_client):
    """RLS: 시드 가계부 중 지민은 1(OWNER)만, 민호는 2만, 하늘은 1(VIEWER)만 본다.

    (다른 테스트가 fresh_ledger로 만든 가계부는 빼고 본다)
    """
    def seed(email):
        return [(x["ledger_id"], x["role"]) for x in make_client(email).get("/api/ledgers").json()
                if x["ledger_id"] <= 2]

    assert seed(JIMIN) == [(1, "OWNER")]
    assert make_client(JIMIN).get("/api/ledgers").json()[0]["member_count"] == 3
    assert seed(MINHO) == [(2, "OWNER")]
    assert seed(HANEUL) == [(1, "VIEWER")]
