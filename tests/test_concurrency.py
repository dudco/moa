"""HTTP 동시성 테스트 (TEST-06, 07, 23, SC-10 b 연타).

사용자별로 로그인한 TestClient의 쿠키를 복사해 스레드마다 클라이언트를 두고, threading.Barrier 뒤 동시에 보낸다.
"""

from __future__ import annotations

import threading
import uuid
from collections import Counter

from fastapi.testclient import TestClient

from .conftest import balance, entry_count
from .test_entries import add_budget, expense


def run_together(app, calls) -> list:
    """calls: [(로그인한 클라이언트, method, url, kwargs)] → 동시에 보낸 응답 목록(같은 순서)."""
    barrier = threading.Barrier(len(calls))
    out: list = [None] * len(calls)

    def worker(i, src, method, url, kw):
        c = TestClient(app, cookies=dict(src.cookies))
        barrier.wait()
        out[i] = getattr(c, method)(url, **kw)

    threads = [threading.Thread(target=worker, args=(i, *call)) for i, call in enumerate(calls)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(60)
    return out


def test_cash_double_spend(app, fresh_ledger, owner_conn):
    """TEST-06 (SC-07): 잔액 10,000원 현금에 7,000원 지출 2건 동시 → 정확히 1건만 성공."""
    L = fresh_ledger
    before = entry_count(owner_conn, L.id)
    r = run_together(app, [
        (L.owner, "post", L.url("/entries"), {"json": expense(L.cash, (12, 7000), merchant="김밥천국")}),
        (L.editor, "post", L.url("/entries"), {"json": expense(L.cash, (14, 7000), merchant="메가커피")}),
    ])
    assert sorted(x.status_code for x in r) == [201, 409]
    fail = next(x for x in r if x.status_code == 409).json()
    assert fail["error"] == "INSUFFICIENT_BALANCE"
    assert fail["message"] == "현금 잔액이 부족합니다 (현재 3000원, 필요 7000원)"
    assert balance(owner_conn, L.cash) == 3000
    assert entry_count(owner_conn, L.id) == before + 1


def test_strict_budget_race(app, fresh_ledger, owner_conn):
    """TEST-07 (SC-08): 엄격 예산 잔여 20,000원에 서로 다른 지갑으로 15,000원 2건 → 1건만 성공.

    지민 요청에 X-Moa-Pause: before_commit:1.0 → 서준 요청이 예산 행 잠금을 기다렸다가 새 스냅샷으로 합계.
    """
    L = fresh_ledger
    add_budget(owner_conn, L.id, 5, 100_000, strict=True)                 # 문화·여가 엄격 10만 원
    r = L.owner.post(L.url("/entries"), json=expense(L.bank, (22, 80_000)))
    assert r.status_code == 201
    assert r.json()["warnings"] == ["문화·여가 80,000 / 100,000원 (80.0%)"]

    r = run_together(app, [
        (L.owner, "post", L.url("/entries"),
         {"json": expense(L.card, (23, 15000), merchant="디즈니+"), "headers": {"X-Moa-Pause": "before_commit:1.0"}}),
        (L.editor, "post", L.url("/entries"), {"json": expense(L.bank, (24, 15000), merchant="CGV")}),
    ])
    codes = [x.status_code for x in r]
    assert sorted(codes) == [201, 409], [x.text for x in r]
    fail = next(x for x in r if x.status_code == 409).json()
    assert fail["error"] == "BUDGET_EXCEEDED"
    assert fail["message"] == "엄격 예산 초과: 문화·여가 (사용 110000원 > 한도 100000원)"
    ok = next(x for x in r if x.status_code == 201).json()
    assert ok["warnings"] == ["문화·여가 95,000 / 100,000원 (95.0%)"]
    spent = owner_conn.execute(
        "SELECT sum(l.debit - l.credit) FROM journal_line l JOIN account a USING (account_id)\n"
        "WHERE l.ledger_id = %s AND COALESCE(a.parent_id, a.account_id) = 5", [L.id]).fetchone()[0]
    assert spent == 95_000


def test_cross_transfers_no_deadlock(app, fresh_ledger, owner_conn):
    """TEST-23: 통장 ↔ 카드 반대 방향 이체 40쌍(80건) 동시 → 모두 201, 교착·503 0건, 잔액 원래대로."""
    L = fresh_ledger
    L.owner.post(L.url("/entries"), json=expense(L.card, (21, 40_000)))   # 카드 빚 40,000 (카드→통장 이체 재료)
    bank0, card0 = balance(owner_conn, L.bank), balance(owner_conn, L.card)
    calls = []
    for i in range(40):
        for src, dst, who in ((L.bank, L.card, L.owner), (L.card, L.bank, L.editor)):
            calls.append((who, "post", L.url("/entries"),
                          {"json": {"kind": "TRANSFER", "entry_date": "2026-11-14", "wallet_id": src,
                                    "to_wallet_id": dst, "amount": 1000}}))
    r = run_together(app, calls)
    codes = Counter(x.status_code for x in r)
    assert codes == {201: 80}, {k: v for k, v in codes.items()} | {"sample": [x.text for x in r if x.status_code != 201][:3]}
    assert (balance(owner_conn, L.bank), balance(owner_conn, L.card)) == (bank0, card0)


def test_double_submit_same_key(app, fresh_ledger, owner_conn):
    """SC-10 (b) 연타: 같은 Idempotency-Key로 동시에 2번 → 201 1번 + 200 replay 1번, 전표 1개."""
    L = fresh_ledger
    key = str(uuid.uuid4())
    before = entry_count(owner_conn, L.id)
    call = (L.editor, "post", L.url("/entries"),
            {"json": expense(L.card, (14, 4500)), "headers": {"Idempotency-Key": key}})
    r = run_together(app, [call, call])
    assert sorted(x.status_code for x in r) == [200, 201]
    assert len({x.json()["entry_id"] for x in r}) == 1
    assert entry_count(owner_conn, L.id) == before + 1
    assert balance(owner_conn, L.card) == 4500
