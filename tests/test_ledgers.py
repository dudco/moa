"""FEAT-02·03: 가계부·구성원·지갑·계정과목 API (TEST-03, SC-01, SC-11 일부)."""

from __future__ import annotations

from .conftest import HANEUL, JIMIN, MINHO, SEOJUN, balance, entry_count


def test_create_ledger_and_opening_entries(make_client, owner_conn):
    """TEST-03: 가계부 생성 → OWNER 1행 + 기초 순자산 자동, 지갑 추가 → OPENING 전표."""
    c = make_client(JIMIN)
    r = c.post("/api/ledgers", json={"name": "테스트"})
    assert r.status_code == 201
    lid = r.json()["ledger_id"]
    assert r.json() == {"ledger_id": lid, "my_role": "OWNER"}

    r = c.post(f"/api/ledgers/{lid}/wallets",
               json={"name": "현금 지갑", "wallet_type": "CASH", "opening_balance": 100000,
                     "opening_date": "2025-01-01"})
    assert r.status_code == 201, r.text
    w = r.json()
    assert w["account_type"] == "ASSET" and w["balance"] == 100000 and w["opening_entry_id"]

    r = c.post(f"/api/ledgers/{lid}/wallets", json={"name": "신한카드", "wallet_type": "CARD"})
    assert r.json()["account_type"] == "LIABILITY" and r.json()["balance"] == 0
    assert r.json()["opening_entry_id"] is None

    # 카드 기초 잔액(갚을 돈): 차변 자본 / 대변 카드
    r = c.post(f"/api/ledgers/{lid}/wallets", json={"name": "옛 카드", "wallet_type": "CARD",
                                                    "opening_balance": 30000})
    assert r.json()["balance"] == 30000

    members = owner_conn.execute("SELECT user_id, role FROM ledger_member WHERE ledger_id = %s", [lid]).fetchall()
    assert members == [(2, "OWNER")]
    lines = owner_conn.execute(
        "SELECT a.account_type, l.debit, l.credit FROM journal_line l JOIN account a USING (account_id)\n"
        "JOIN journal_entry e USING (entry_id) WHERE e.entry_id = %s ORDER BY l.line_no", [w["opening_entry_id"]]
    ).fetchall()
    assert lines == [("ASSET", 100000, 0), ("EQUITY", 0, 100000)]

    r = c.get(f"/api/ledgers/{lid}/wallets", params={"month": "2025-01-15"})
    body = r.json()
    assert body["net_worth"] == 100000 - 30000
    cash = next(x for x in body["wallets"] if x["name"] == "현금 지갑")
    assert cash["month_increase"] == 100000 and cash["month_decrease"] == 0

    assert any(x["ledger_id"] == lid and x["role"] == "OWNER" for x in c.get("/api/ledgers").json())


def test_ledger_name_validation(make_client):
    c = make_client(JIMIN)
    r = c.post("/api/ledgers", json={"name": "   "})
    assert r.status_code == 422 and r.json()["error"] == "VALIDATION_ERROR"


def test_members_add_update_remove(fresh_ledger):
    L = fresh_ledger
    # SC-01: 없는 이메일 404, 이미 구성원 409
    r = L.owner.post(L.url("/members"), json={"email": "nobody@example.com", "role": "VIEWER"})
    assert r.status_code == 404
    assert r.json()["message"] == "가입되지 않은 이메일입니다 (nobody@example.com)"
    r = L.owner.post(L.url("/members"), json={"email": "SEOJUN@example.com", "role": "VIEWER"})
    assert r.status_code == 409 and r.json()["error"] == "ALREADY_MEMBER"
    # OWNER로는 초대 불가 (스키마 검증)
    r = L.owner.post(L.url("/members"), json={"email": MINHO, "role": "OWNER"})
    assert r.status_code == 422

    # SC-11: EDITOR는 구성원 관리 불가 → RLS가 403
    r = L.editor.post(L.url("/members"), json={"email": MINHO, "role": "EDITOR"})
    assert r.status_code == 403 and r.json()["error"] == "FORBIDDEN"
    assert "ledger_member" in r.json()["detail"]["db"]

    members = {m["email"]: m["role"] for m in L.viewer.get(L.url("/members")).json()}
    assert members == {JIMIN: "OWNER", SEOJUN: "EDITOR", HANEUL: "VIEWER"}

    r = L.owner.patch(L.url("/members/4"), json={"role": "EDITOR"})
    assert r.status_code == 200 and r.json() == {"user_id": 4, "role": "EDITOR"}
    assert L.editor.patch(L.url("/members/4"), json={"role": "VIEWER"}).status_code == 403
    r = L.owner.patch(L.url("/members/2"), json={"role": "EDITOR"})          # 자기(OWNER) 역할 변경 불가
    assert r.status_code == 403 and "소유자" in r.json()["message"]
    assert L.owner.patch(L.url("/members/5"), json={"role": "EDITOR"}).status_code == 404

    assert L.owner.delete(L.url("/members/4")).status_code == 204
    assert L.viewer.get(L.url("/members")).status_code == 403              # 제외되면 NOT_A_MEMBER
    assert L.viewer.get(L.url("/members")).json()["error"] == "NOT_A_MEMBER"
    assert L.owner.delete(L.url("/members/2")).status_code == 403


def test_not_a_member(make_client):
    c = make_client(JIMIN)
    r = c.get("/api/ledgers/2/wallets")
    assert r.status_code == 403 and r.json()["error"] == "NOT_A_MEMBER"


def test_wallet_permissions_and_duplicates(fresh_ledger, owner_conn):
    L = fresh_ledger
    before = entry_count(owner_conn, L.id)
    # SC-11: EDITOR가 지갑 추가 → RLS 403 (account)
    r = L.editor.post(L.url("/wallets"), json={"name": "몰래 통장", "wallet_type": "BANK"})
    assert r.status_code == 403 and "account" in r.json()["detail"]["db"]
    # 같은 이름 409, 기초 잔액이 있어도 전표 남지 않음
    r = L.owner.post(L.url("/wallets"), json={"name": "현금", "wallet_type": "CASH", "opening_balance": 5000})
    assert r.status_code == 409 and r.json()["message"] == "같은 이름의 계정이 이미 있습니다"
    assert entry_count(owner_conn, L.id) == before
    r = L.owner.post(L.url("/wallets"), json={"name": "x", "wallet_type": "CASH", "opening_balance": -1})
    assert r.status_code == 422


def test_categories_tree_create_deactivate(fresh_ledger):
    """SC-01: 2단계까지만, 유형 불일치 422, 비활성화."""
    L = fresh_ledger
    r = L.owner.post(L.url("/accounts"), json={"name": "반려동물", "account_type": "EXPENSE"})
    assert r.status_code == 201
    pet = r.json()["account_id"]
    r = L.owner.post(L.url("/accounts"), json={"name": "사료·간식", "account_type": "EXPENSE", "parent_id": pet})
    food = r.json()["account_id"]
    r = L.owner.post(L.url("/accounts"), json={"name": "간식", "account_type": "EXPENSE", "parent_id": food})
    assert r.status_code == 422
    assert r.json()["message"].startswith("계정과목은 2단계까지만 만들 수 있습니다")
    r = L.owner.post(L.url("/accounts"), json={"name": "용돈", "account_type": "REVENUE", "parent_id": pet})
    assert r.status_code == 422
    # 시스템 대분류 아래 가계부 전용 소분류
    r = L.owner.post(L.url("/accounts"), json={"name": "배달", "account_type": "EXPENSE", "parent_id": 1})
    assert r.status_code == 201
    delivery = r.json()["account_id"]
    assert L.editor.post(L.url("/accounts"), json={"name": "x", "account_type": "EXPENSE"}).status_code == 403

    tree = L.viewer.get(L.url("/accounts"), params={"type": "EXPENSE"}).json()
    by_id = {n["account_id"]: n for n in tree}
    assert by_id[1]["is_system"] and any(c["account_id"] == delivery and not c["is_system"]
                                         for c in by_id[1]["children"])
    assert [c["name"] for c in by_id[pet]["children"]] == ["사료·간식"]
    revenue = L.viewer.get(L.url("/accounts"), params={"type": "REVENUE"}).json()
    assert {n["name"] for n in revenue} >= {"급여", "부수입", "금융수입"}

    assert L.editor.post(L.url(f"/accounts/{food}/deactivate")).status_code == 403
    assert L.owner.post(L.url(f"/accounts/{food}/deactivate")).json() == {"account_id": food, "is_active": False}
    tree = L.owner.get(L.url("/accounts")).json()
    assert next(n for n in tree if n["account_id"] == pet)["children"] == []
    assert L.owner.post(L.url("/accounts/12/deactivate")).status_code == 404     # 시스템 계정은 여기서 불가
    assert L.owner.post(L.url("/accounts/999999/deactivate")).status_code == 404


def test_deactivated_wallet_rejects_new_lines(fresh_ledger, owner_conn):
    L = fresh_ledger
    assert L.owner.post(L.url(f"/accounts/{L.cash}/deactivate")).status_code == 200
    r = L.owner.post(L.url("/entries"), json={"kind": "EXPENSE", "entry_date": "2026-11-08", "wallet_id": L.cash,
                                              "splits": [{"account_id": 12, "amount": 1000}]})
    assert r.status_code == 422, r.text
    assert balance(owner_conn, L.cash) == 10_000
