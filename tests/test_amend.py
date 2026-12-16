"""FEAT-06·07: 전표 상세·취소·정정 (TEST-12, 13, SC-10 a·c)."""

from __future__ import annotations

import uuid

from .conftest import balance, entry_count
from .test_concurrency import run_together
from .test_entries import DAY, expense


def _post(L, client, body) -> int:
    r = client.post(L.url("/entries"), json=body)
    assert r.status_code == 201, r.text
    return r.json()["entry_id"]


def test_detail_and_cancel_twice(fresh_ledger, owner_conn):
    """TEST-13: 수입 취소 201(통장 −45,000), 두 번째 취소 409 NOT_EDITABLE."""
    L = fresh_ledger
    eid = _post(L, L.owner, {"kind": "INCOME", "entry_date": DAY, "wallet_id": L.bank,
                             "splits": [{"account_id": 10, "amount": 45000}], "merchant": "당근마켓",
                             "tags": ["중고"]})
    d = L.viewer.get(L.url(f"/entries/{eid}")).json()
    assert d["kind"] == "INCOME" and d["created_by"] == "김지민" and d["tags"] == ["중고"]
    assert [(x["account"], x["debit"], x["credit"]) for x in d["lines"]] == [("통장", 45000, 0), ("부수입", 0, 45000)]
    assert d["reversed_by"] is None

    r = L.owner.post(L.url(f"/entries/{eid}/cancel"))
    assert r.status_code == 201, r.text
    rev = r.json()["reversal_entry_id"]
    assert r.json()["balances"] == [{"account_id": L.bank, "name": "통장", "balance": 1_000_000}]

    r = L.owner.post(L.url(f"/entries/{eid}/cancel"))
    assert r.status_code == 409 and r.json()["error"] == "NOT_EDITABLE"
    assert r.json()["message"] == f"이미 취소되었거나 정정할 수 없는 전표입니다 (#{eid})"

    d = L.owner.get(L.url(f"/entries/{eid}")).json()
    assert d["reversed_by"] == rev
    r = L.owner.get(L.url(f"/entries/{rev}")).json()
    assert r["kind"] == "REVERSAL" and r["reverses_entry_id"] == eid and r["description"] == "취소: 당근마켓"
    assert [(x["account"], x["debit"], x["credit"]) for x in r["lines"]] == [("통장", 0, 45000), ("부수입", 45000, 0)]
    # 역분개 자체·기초 잔액 전표는 취소할 수 없다
    assert L.owner.post(L.url(f"/entries/{rev}/cancel")).status_code == 409
    opening = owner_conn.execute("SELECT entry_id FROM journal_entry WHERE ledger_id = %s AND entry_kind = 'OPENING'"
                                 " LIMIT 1", [L.id]).fetchone()[0]
    assert L.owner.post(L.url(f"/entries/{opening}/cancel")).json()["error"] == "NOT_EDITABLE"


def test_cancel_errors(fresh_ledger, owner_conn):
    L = fresh_ledger
    # 수입을 쓰고 나서 취소하면 잔액이 0 미만 → 409
    eid = _post(L, L.owner, {"kind": "INCOME", "entry_date": DAY, "wallet_id": L.cash,
                             "splits": [{"account_id": 10, "amount": 5000}]})
    _post(L, L.owner, expense(L.cash, (12, 14000)))
    r = L.owner.post(L.url(f"/entries/{eid}/cancel"))
    assert r.status_code == 409 and r.json()["error"] == "INSUFFICIENT_BALANCE"
    # VIEWER 403, 다른 가계부·없는 전표 404
    assert L.viewer.post(L.url(f"/entries/{eid}/cancel")).status_code == 403
    assert L.owner.post(L.url("/entries/1/cancel")).status_code == 404          # 시드 가계부 1의 전표
    assert L.owner.get(L.url("/entries/1")).status_code == 404
    assert L.owner.get(L.url("/entries/99999999")).status_code == 404
    # after_reverse 장애 → 롤백
    other = _post(L, L.owner, expense(L.card, (12, 1000)))
    before = entry_count(owner_conn, L.id)
    r = L.owner.post(L.url(f"/entries/{other}/cancel"), headers={"X-Moa-Fault": "after_reverse"})
    assert r.status_code == 500 and entry_count(owner_conn, L.id) == before


def test_cancel_idempotent(fresh_ledger):
    L = fresh_ledger
    eid = _post(L, L.owner, expense(L.card, (12, 3000)))
    key = str(uuid.uuid4())
    r1 = L.owner.post(L.url(f"/entries/{eid}/cancel"), headers={"Idempotency-Key": key})
    r2 = L.owner.post(L.url(f"/entries/{eid}/cancel"), headers={"Idempotency-Key": key})
    assert r1.status_code == 201 and r2.status_code == 200
    assert r2.json() == {"reversal_entry_id": r1.json()["reversal_entry_id"], "replayed": True}
    # 정정도 같은 키 재전송은 같은 결과
    eid = _post(L, L.owner, expense(L.card, (12, 5000)))
    key = str(uuid.uuid4())
    a1 = L.owner.post(L.url(f"/entries/{eid}/amend"), json=expense(L.card, (12, 6000)), headers={"Idempotency-Key": key})
    a2 = L.owner.post(L.url(f"/entries/{eid}/amend"), json=expense(L.card, (12, 6000)), headers={"Idempotency-Key": key})
    assert a1.status_code == 201 and a2.status_code == 200
    assert a2.json() == {"reversal_entry_id": a1.json()["reversal_entry_id"],
                         "new_entry_id": a1.json()["new_entry_id"], "replayed": True}


def test_amend_and_search_shows_only_new(fresh_ledger, owner_conn):
    """정정: 원 전표는 그대로 두고 역분개 + 새 전표. 검색에는 새 전표만."""
    L = fresh_ledger
    eid = _post(L, L.owner, expense(L.card, (12, 48000), merchant="교촌치킨", description="저녁"))
    r = L.editor.post(L.url(f"/entries/{eid}/amend"),
                      json=expense(L.card, (12, 24000), (14, 4000), merchant="교촌치킨", description="반반 나눔"))
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["balances"] == [{"account_id": L.card, "name": "카드", "balance": 28000}]
    assert body["lines"][0] == {"account_id": L.card, "debit": 0, "credit": 28000}

    old = L.owner.get(L.url(f"/entries/{eid}")).json()
    assert old["reversed_by"] == body["reversal_entry_id"] and old["amended_by"] == body["new_entry_id"]
    new = L.owner.get(L.url(f"/entries/{body['new_entry_id']}")).json()
    assert new["amends_entry_id"] == eid and new["created_by"] == "박서준"

    page = L.owner.get(L.url("/entries"), params={"from": "2026-11-01", "to": "2026-11-30", "kind": "EXPENSE"}).json()
    assert [x["entry_id"] for x in page["items"]] == [body["new_entry_id"]]
    assert page["items"][0]["debit_accounts"] == "외식 / 카페·간식" and page["total_amount"] == 28000

    # 이미 정정된 전표를 다시 정정 → 409 NOT_EDITABLE (순차)
    r = L.owner.post(L.url(f"/entries/{eid}/amend"), json=expense(L.card, (12, 1000)))
    assert r.status_code == 409 and r.json()["error"] == "NOT_EDITABLE"
    # 정정 내용이 잘못되면(잔액 부족) 역분개까지 롤백
    before = entry_count(owner_conn, L.id)
    r = L.owner.post(L.url(f"/entries/{body['new_entry_id']}/amend"), json=expense(L.cash, (12, 50_000)))
    assert r.status_code == 409 and r.json()["error"] == "INSUFFICIENT_BALANCE"
    assert entry_count(owner_conn, L.id) == before and balance(owner_conn, L.card) == 28000


def test_concurrent_amend(app, fresh_ledger, owner_conn):
    """TEST-12 (SC-10 a): 같은 전표를 동시에 정정 → 201 1건 + 409 ALREADY_AMENDED 1건."""
    L = fresh_ledger
    eid = _post(L, L.owner, expense(L.card, (12, 48000), merchant="교촌치킨"))
    r = run_together(app, [
        (L.owner, "post", L.url(f"/entries/{eid}/amend"),
         {"json": expense(L.card, (12, 52000)), "headers": {"X-Moa-Pause": "before_commit:1.0"}}),
        (L.editor, "post", L.url(f"/entries/{eid}/amend"),
         {"json": expense(L.card, (12, 24000), description="반반 나눔")}),
    ])
    codes = sorted(x.status_code for x in r)
    assert codes == [201, 409], [x.text for x in r]
    loser = next(x for x in r if x.status_code == 409).json()
    assert loser["error"] in ("ALREADY_AMENDED", "NOT_EDITABLE")
    winner = next(x for x in r if x.status_code == 201).json()
    assert balance(owner_conn, L.card) == next(
        ln["credit"] for ln in winner["lines"] if ln["account_id"] == L.card)
    assert owner_conn.execute("SELECT count(*) FROM journal_entry WHERE reverses_entry_id = %s",
                              [eid]).fetchone()[0] == 1
