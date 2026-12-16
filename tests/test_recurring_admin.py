"""FEAT-11·12: 정기 거래 규칙·실행기, 관리자 시스템 계정·정합성 점검 (TEST-22, 28, SC-06, SC-12).

실행기는 DB 전체의 날짜가 된 규칙을 처리하므로, 시드 규칙(1·2·4)을 다루는 TEST-22를 이 파일의 맨 앞에 둔다.
"""

from __future__ import annotations

import threading
from datetime import date

from src import db
from src.services.recurring import run_recurring_rules

from .conftest import ADMIN, JIMIN, balance, entry_count
from .test_entries import add_budget

D = date(2026, 11, 25)


def run(run_date: date = D):
    with db.connect("batch") as conn:
        return run_recurring_rules(conn, run_date)


def test_two_runners_concurrently(owner_conn, make_client):
    """TEST-22 (SC-06): 실행기 2개 동시 → 시드 규칙의 새 전표 정확히 3개, 재실행 0, 일반 사용자 403."""
    bank0, card0 = balance(owner_conn, 102), balance(owner_conn, 103)
    out, barrier = [], threading.Barrier(2)

    def worker():
        barrier.wait()
        out.append(run())

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert sum(r.created for r in out) == 3 and sum(r.failed for r in out) == 0
    made = sorted((e["rule"], e["date"]) for r in out for e in r.entries)
    assert made == [(1, D), (2, D), (4, date(2026, 11, 15))]
    assert balance(owner_conn, 102) == bank0 + 7_000_000 and balance(owner_conn, 103) == card0 + 89_000
    nxt = dict(owner_conn.execute("SELECT recurring_id, next_run_date FROM recurring_rule WHERE recurring_id IN (1,2,4)"))
    assert nxt == {1: date(2026, 12, 25), 2: date(2026, 12, 25), 4: date(2026, 12, 15)}

    admin = make_client(ADMIN)
    r = admin.post("/api/admin/recurring/run", params={"date": "2026-11-25"})
    assert r.status_code == 200 and r.json()["created"] == 0 and r.json()["entries"] == []
    r = make_client(JIMIN).post("/api/admin/recurring/run", params={"date": "2026-11-25"})
    assert r.status_code == 403 and r.json()["message"] == "관리자만 사용할 수 있습니다"


def test_rule_create_validation(fresh_ledger):
    """FUNC-31: OWNER만, 계정 확인, 31일 규칙은 짧은 달 말일."""
    L = fresh_ledger
    body = {"kind": "EXPENSE", "wallet_id": L.card, "account_id": 16, "amount": 89000, "day_of_month": 31,
            "start_month": "2027-02-01", "description": "휴대폰"}
    r = L.owner.post(L.url("/recurring-rules"), json=body)
    assert r.status_code == 201, r.text
    assert r.json()["next_run_date"] == "2027-02-28"
    assert L.editor.post(L.url("/recurring-rules"), json=body).status_code == 403
    r = L.owner.post(L.url("/recurring-rules"), json={**body, "account_id": 26})        # 지출에 수익 계정
    assert r.status_code == 422 and r.json()["detail"][0]["field"] == "account_id"
    r = L.owner.post(L.url("/recurring-rules"), json={**body, "wallet_id": 201})        # 민호 가계부 지갑(안 보임)
    assert r.status_code == 422 and r.json()["error"] == "INVALID_ACCOUNT"
    r = L.owner.post(L.url("/recurring-rules"), json={**body, "wallet_id": 102})        # 지민의 다른 가계부 지갑
    assert r.status_code == 422 and r.json()["detail"][0]["field"] == "wallet_id"
    r = L.owner.post(L.url("/recurring-rules"), json={**body, "end_month": "2026-12-01"})
    assert r.status_code == 422
    rules = L.viewer.get(L.url("/recurring-rules")).json()
    assert [(x["account"], x["wallet"], x["is_active"]) for x in rules] == [("통신비", "카드", True)]
    rid = rules[0]["recurring_id"]
    assert L.editor.post(L.url(f"/recurring-rules/{rid}/deactivate")).status_code == 403
    assert L.owner.post(L.url(f"/recurring-rules/{rid}/deactivate")).json()["is_active"] is False


def test_runner_catch_up_end_month_and_failures(fresh_ledger, owner_conn):
    """밀린 달 반복, 종료월 뒤 비활성화, 잔액 부족은 그 규칙만 실패(다음에 재시도), 엄격 예산 제외."""
    L = fresh_ledger
    add_budget(owner_conn, L.id, 5, 1000, strict=True)
    rules = {
        "salary": {"kind": "INCOME", "wallet_id": L.bank, "account_id": 26, "amount": 100_000,
                   "day_of_month": 25, "start_month": "2026-09-01"},
        "ott": {"kind": "EXPENSE", "wallet_id": L.card, "account_id": 23, "amount": 5000,
                "day_of_month": 31, "start_month": "2026-09-01", "end_month": "2026-10-01"},
        "rent": {"kind": "EXPENSE", "wallet_id": L.cash, "account_id": 15, "amount": 20_000,
                 "day_of_month": 1, "start_month": "2026-11-01"},
    }
    ids = {k: L.owner.post(L.url("/recurring-rules"), json=v).json()["recurring_id"] for k, v in rules.items()}
    before = entry_count(owner_conn, L.id)

    r = run()
    mine = sorted((e["rule"], e["date"]) for e in r.entries if e["rule"] in ids.values())
    assert mine == sorted([(ids["salary"], date(2026, 9, 25)), (ids["salary"], date(2026, 10, 25)),
                           (ids["salary"], D), (ids["ott"], date(2026, 9, 30)), (ids["ott"], date(2026, 10, 31))])
    assert [f["rule"] for f in r.failures] == [ids["rent"]]
    assert r.failures[0]["error"] == "INSUFFICIENT_BALANCE"
    assert entry_count(owner_conn, L.id) == before + 5
    assert balance(owner_conn, L.card) == 10_000                    # 엄격 예산 1,000원이어도 정기 지출은 기록
    state = {r[0]: (r[1], r[2]) for r in owner_conn.execute(
        "SELECT recurring_id, is_active, next_run_date FROM recurring_rule WHERE ledger_id = %s", [L.id])}
    assert state[ids["ott"]] == (False, date(2026, 11, 30))
    assert state[ids["salary"]] == (True, date(2026, 12, 25))
    assert state[ids["rent"]] == (True, date(2026, 11, 1))           # 실패 → 날짜 그대로, 다음에 재시도

    L.owner.post(L.url("/entries"), json={"kind": "INCOME", "entry_date": "2026-11-20", "wallet_id": L.cash,
                                          "splits": [{"account_id": 10, "amount": 50_000}]})
    r = run()
    assert [(e["rule"], e["date"]) for e in r.entries if e["rule"] in ids.values()] == [(ids["rent"], date(2026, 11, 1))]


def test_system_accounts(make_client, fresh_ledger):
    """SC-12 / TEST-17: 시스템 계정 추가는 ADMIN만(RLS), 모든 가계부 트리에 나타남."""
    admin, jimin = make_client(ADMIN), make_client(JIMIN)
    r = jimin.post("/api/admin/accounts", json={"name": "보험2", "account_type": "EXPENSE", "parent_id": 6})
    assert r.status_code == 403 and "account" in r.json()["detail"]["db"]
    r = admin.post("/api/admin/accounts", json={"name": "보험", "account_type": "EXPENSE", "parent_id": 6})
    assert r.status_code == 201 and r.json()["scope"] == "SYSTEM"
    aid = r.json()["account_id"]
    tree = fresh_ledger.viewer.get(fresh_ledger.url("/accounts")).json()
    assert any(c["account_id"] == aid and c["is_system"] for n in tree for c in n["children"])
    assert jimin.post(f"/api/admin/accounts/{aid}/deactivate").status_code == 403
    assert admin.post(f"/api/admin/accounts/{aid}/deactivate").json() == {"account_id": aid, "is_active": False}


def test_integrity_check_detects_tampering(make_client, fresh_ledger, owner_conn):
    """TEST-28 (SC-12): 처음엔 0건·시산표 0 → owner로 잔액 변조 → 그 지갑만 보고, 시산표는 여전히 0."""
    admin = make_client(ADMIN)
    r = admin.get("/api/admin/integrity")
    assert r.status_code == 200, r.text
    rep = r.json()
    assert rep["balance_mismatches"] == [] and rep["unbalanced_entries"] == []
    total = [t for t in rep["trial_balance"] if t["ledger"] == "전체"]
    assert total and all(t["diff"] == 0 for t in rep["trial_balance"] if t["type"] == "합계")

    L = fresh_ledger
    owner_conn.execute("UPDATE account SET balance = balance + 5000 WHERE account_id = %s", [L.cash])
    try:
        rep = admin.get("/api/admin/integrity", params={"ledger_id": L.id}).json()
        assert rep["balance_mismatches"] == [{"ledger_id": L.id, "account_id": L.cash, "name": "현금",
                                              "stored": 15_000, "ledger_sum": 10_000, "diff": 5000}]
        assert [t for t in rep["trial_balance"] if t["ledger"] == "전체"][0]["diff"] == 0
    finally:
        owner_conn.execute("UPDATE account SET balance = balance - 5000 WHERE account_id = %s", [L.cash])
    r = make_client(JIMIN).get("/api/admin/integrity")
    assert r.status_code == 403 and r.json()["message"] == "관리자만 사용할 수 있습니다"


def test_cli(capsys):
    """cron 배치 진입점: python -m src.jobs.recurring --date … (실행할 것이 없으면 종료 코드 0)."""
    from src.jobs.recurring import main

    assert main(["--date", "2026-01-01"]) == 0
    assert "2026-01-01 정기 거래: 생성 0 · 건너뜀 0 · 실패 0" in capsys.readouterr().out
