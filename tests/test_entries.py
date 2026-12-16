"""FEAT-04·05: 전표 기록 API (TEST-04, 05, 08 ~ 11, SC-10 b, SC-11 일부).

테스트마다 새 가계부(fresh_ledger)를 쓰므로 잔액은 현금 10,000 · 통장 1,000,000 · 카드 0에서 시작한다.
"""

from __future__ import annotations

import threading
import time
import uuid

import psycopg
import pytest

from .conftest import SUPERUSER_URL, balance, entry_count

DAY = "2026-11-08"


def expense(wallet: int, *splits: tuple[int, int], **kw) -> dict:
    return {"kind": "EXPENSE", "entry_date": DAY, "wallet_id": wallet,
            "splits": [{"account_id": a, "amount": n} for a, n in splits], **kw}


def add_budget(owner_conn, ledger_id: int, account_id: int | None, amount: int, strict: bool = False) -> None:
    owner_conn.execute(
        "INSERT INTO budget (ledger_id, budget_month, account_id, amount, is_strict, created_by)\n"
        "VALUES (%s, '2026-11-01', %s, %s, %s, 2)", [ledger_id, account_id, amount, strict])


def test_expense_income_split_and_budget_warning(fresh_ledger, owner_conn):
    """TEST-04 (SC-02): 지출·수입·분할 분개, 지갑 잔액, 예산 경고."""
    L = fresh_ledger
    add_budget(owner_conn, L.id, 4, 100_000)               # 생활·쇼핑 10만 원, 알림 80%
    add_budget(owner_conn, L.id, 1, 1_000_000)             # 식비

    r = L.editor.post(L.url("/entries"), json=expense(L.cash, (12, 9000), merchant="김밥천국",
                                                      description="점심", tags=["회사"]))
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["lines"] == [{"account_id": L.cash, "debit": 0, "credit": 9000},
                             {"account_id": 12, "debit": 9000, "credit": 0}]
    assert body["balances"] == [{"account_id": L.cash, "name": "현금", "balance": 1000}]
    assert body["warnings"] == []

    r = L.owner.post(L.url("/entries"), json={"kind": "INCOME", "entry_date": DAY, "wallet_id": L.bank,
                                              "splits": [{"account_id": 10, "amount": 45000}],
                                              "merchant": "당근마켓"})
    assert r.status_code == 201
    assert r.json()["lines"] == [{"account_id": L.bank, "debit": 45000, "credit": 0},
                                 {"account_id": 10, "debit": 0, "credit": 45000}]
    assert r.json()["balances"][0]["balance"] == 1_045_000

    # 분할: 카드 50,000 = 장보기 32,000 + 생필품 18,000 → 생활·쇼핑은 아직 18%
    r = L.owner.post(L.url("/entries"), json=expense(L.card, (21, 18000), (13, 32000), merchant="이마트"))
    assert r.status_code == 201
    assert r.json()["lines"] == [{"account_id": L.card, "debit": 0, "credit": 50000},
                                 {"account_id": 13, "debit": 32000, "credit": 0},
                                 {"account_id": 21, "debit": 18000, "credit": 0}]
    assert r.json()["balances"] == [{"account_id": L.card, "name": "카드", "balance": 50000}]
    assert r.json()["warnings"] == []

    r = L.owner.post(L.url("/entries"), json=expense(L.card, (21, 67000)))
    assert r.json()["warnings"] == ["생활·쇼핑 85,000 / 100,000원 (85.0%)"]
    # 식비 예산은 이번 전표와 상관없으니 경고 대상 아님, 월 전체 예산 없음
    tags = owner_conn.execute("SELECT name FROM tag WHERE ledger_id = %s", [L.id]).fetchall()
    assert tags == [("회사",)]


def test_transfer_keeps_net_worth(fresh_ledger):
    """TEST-05 (SC-03): 카드 대금 이체 → 통장 −, 카드(부채) −, 순자산 그대로."""
    L = fresh_ledger
    L.owner.post(L.url("/entries"), json=expense(L.card, (21, 70000)))
    before = L.owner.get(L.url("/wallets"), params={"month": DAY}).json()
    r = L.owner.post(L.url("/entries"), json={"kind": "TRANSFER", "entry_date": DAY, "wallet_id": L.bank,
                                              "to_wallet_id": L.card, "amount": 70000})
    assert r.status_code == 201, r.text
    assert r.json()["balances"] == [{"account_id": L.bank, "name": "통장", "balance": 930_000},
                                    {"account_id": L.card, "name": "카드", "balance": 0}]
    after = L.owner.get(L.url("/wallets"), params={"month": DAY}).json()
    assert after["net_worth"] == before["net_worth"]
    card = next(w for w in after["wallets"] if w["account_id"] == L.card)
    assert card["month_increase"] == 70000 and card["month_decrease"] == 70000

    r = L.owner.post(L.url("/entries"), json={"kind": "TRANSFER", "wallet_id": L.bank, "to_wallet_id": L.bank,
                                              "amount": 1})
    assert r.status_code == 422
    r = L.owner.post(L.url("/entries"), json={"kind": "TRANSFER", "wallet_id": L.bank, "to_wallet_id": 12,
                                              "amount": 1})
    assert r.status_code == 422 and r.json()["error"] == "INVALID_ENTRY"


def test_insufficient_balance(fresh_ledger, owner_conn):
    L = fresh_ledger
    r = L.owner.post(L.url("/entries"), json=expense(L.cash, (12, 10_001)))
    assert r.status_code == 409
    assert r.json()["message"] == "현금 잔액이 부족합니다 (현재 10000원, 필요 10001원)"
    assert balance(owner_conn, L.cash) == 10_000


def test_permissions_and_invalid_accounts(fresh_ledger, client):
    """SC-11: VIEWER 403(RLS), 다른 가계부 계정 422, 로그인 없이 401, 입력 검증 422."""
    L = fresh_ledger
    r = L.viewer.post(L.url("/entries"), json=expense(L.cash, (12, 5000)))
    assert r.status_code == 403 and "journal_entry" in r.json()["detail"]["db"]
    r = L.owner.post(L.url("/entries"), json=expense(201, (12, 5000)))           # 민호 가계부 지갑
    assert r.status_code == 422 and r.json()["error"] == "INVALID_ACCOUNT"
    assert r.json()["detail"] == {"account_ids": [201]}
    r = L.owner.post(L.url("/entries"), json=expense(L.cash, (10, 5000)))        # 지출에 수익 계정
    assert r.status_code == 422 and r.json()["error"] == "INVALID_ENTRY"
    r = L.owner.post(L.url("/entries"), json=expense(L.cash, (12, 0)))
    assert r.status_code == 422 and r.json()["error"] == "VALIDATION_ERROR"
    r = L.owner.post(L.url("/entries"), json=expense(L.cash, (12, 1000), (12, 1000)))
    assert r.status_code == 422
    r = L.owner.post(L.url("/entries"), json=expense(L.cash))
    assert r.status_code == 422
    r = L.owner.post(L.url("/entries"), json=expense(L.cash, (12, 1000), merchant="x" * 51))
    assert r.status_code == 422 and r.json()["detail"][0]["field"] == "merchant"
    assert client.post(L.url("/entries"), json=expense(L.cash, (12, 1000))).status_code == 401


def test_idempotency_key_replay(fresh_ledger, owner_conn):
    """SC-10 (b): 같은 Idempotency-Key 재전송 → 200 + Idempotent-Replayed, 전표 1개."""
    L = fresh_ledger
    key = str(uuid.uuid4())
    before = entry_count(owner_conn, L.id)
    r1 = L.editor.post(L.url("/entries"), json=expense(L.card, (14, 4500), merchant="메가커피"),
                       headers={"Idempotency-Key": key})
    r2 = L.editor.post(L.url("/entries"), json=expense(L.card, (14, 4500), merchant="메가커피"),
                       headers={"Idempotency-Key": key})
    assert r1.status_code == 201 and r2.status_code == 200
    assert r2.headers["Idempotent-Replayed"] == "true"
    assert r2.json() == {"entry_id": r1.json()["entry_id"], "replayed": True}
    assert entry_count(owner_conn, L.id) == before + 1
    assert balance(owner_conn, L.card) == 4500
    bad = L.editor.post(L.url("/entries"), json=expense(L.card, (14, 1)), headers={"Idempotency-Key": "abc"})
    assert bad.status_code == 422


def test_isolation_guard(fresh_ledger, owner_conn):
    """TEST-08: REPEATABLE READ로 지출 기록 → 500 ISOLATION_GUARD, 변화 없음."""
    L = fresh_ledger
    before = entry_count(owner_conn, L.id)
    r = L.owner.post(L.url("/entries"), json=expense(L.card, (23, 1000)),
                     headers={"X-Moa-Isolation": "repeatable_read"})
    assert r.status_code == 500 and r.json()["error"] == "ISOLATION_GUARD"
    assert r.json()["message"] == "지출 기록은 READ COMMITTED 격리 수준에서만 할 수 있습니다 (현재 repeatable read)"
    assert entry_count(owner_conn, L.id) == before and balance(owner_conn, L.card) == 0


def test_tag_check_rolls_back_everything(fresh_ledger, owner_conn):
    """TEST-09 (SC-09 a): 마지막 단계(태그) CHECK 위반 → 헤더·라인·잔액·앞 태그까지 롤백."""
    L = fresh_ledger
    before = entry_count(owner_conn, L.id)
    r = L.owner.post(L.url("/entries"), json=expense(L.bank, (21, 32000), merchant="다이소",
                                                     tags=["집꾸미기", "이사 준비"]))
    assert r.status_code == 422 and r.json()["error"] == "INVALID_TAG"
    assert "ck_tag_name" in r.json()["detail"]["db"]
    assert entry_count(owner_conn, L.id) == before
    assert balance(owner_conn, L.bank) == 1_000_000
    assert owner_conn.execute("SELECT count(*) FROM tag WHERE ledger_id = %s", [L.id]).fetchone()[0] == 0


def test_fault_unbalanced(fresh_ledger, owner_conn):
    """TEST-10 (SC-09 b): 서버가 차변을 1,000원 적게 만드는 버그 → COMMIT에서 지연 트리거가 막음."""
    L = fresh_ledger
    before = entry_count(owner_conn, L.id)
    r = L.owner.post(L.url("/entries"), json=expense(L.card, (12, 9000)), headers={"X-Moa-Fault": "unbalanced"})
    assert r.status_code == 422 and r.json()["error"] == "UNBALANCED_ENTRY"
    assert r.json()["message"].endswith("의 차변 합계(8000)와 대변 합계(9000)가 다릅니다")
    assert entry_count(owner_conn, L.id) == before and balance(owner_conn, L.card) == 0


def test_fault_after_lines(fresh_ledger, owner_conn):
    """TEST-11 ①: 라인 INSERT 직후 서버 예외 → 500, 롤백."""
    L = fresh_ledger
    before = entry_count(owner_conn, L.id)
    r = L.owner.post(L.url("/entries"), json=expense(L.card, (12, 30000)), headers={"X-Moa-Fault": "after_lines"})
    assert r.status_code == 500
    assert r.json() == {"error": "FAULT_INJECTED", "message": "테스트용 장애 주입 (after_lines)", "detail": None}
    assert entry_count(owner_conn, L.id) == before and balance(owner_conn, L.card) == 0


def test_db_connection_killed_mid_transaction(fresh_ledger, owner_conn):
    """TEST-11 ③: 라인까지 넣고 대기 중 DB 연결이 끊김 → 503 DB_UNAVAILABLE, 롤백.

    (② 서버 강제 종료(kill -9)는 프로세스를 죽여야 해서 수동 시연으로 확인한다.)
    """
    try:
        su = psycopg.connect(SUPERUSER_URL, autocommit=True, connect_timeout=3)
    except psycopg.OperationalError as e:
        pytest.skip(f"superuser 연결 불가 (MOA_TEST_SUPERUSER_URL): {e}")
    L = fresh_ledger
    before = entry_count(owner_conn, L.id)
    result = {}

    def call():
        result["r"] = L.owner.post(L.url("/entries"), json=expense(L.card, (12, 55000)),
                                   headers={"X-Moa-Pause": "after_lines:4"})

    t = threading.Thread(target=call)
    t.start()
    with su:
        pid = None
        for _ in range(50):
            row = su.execute("SELECT pid FROM pg_stat_activity WHERE usename = 'moa_app'\n"
                             "AND datname = current_database() AND state = 'idle in transaction'").fetchone()
            if row:
                pid = row[0]
                break
            time.sleep(0.1)
        assert pid, "대기 중인 moa_app 트랜잭션을 찾지 못함"
        assert balance(owner_conn, L.card) == 0            # 다른 세션에서는 커밋 전 잔액
        su.execute("SELECT pg_terminate_backend(%s)", [pid])
    t.join(30)
    r = result["r"]
    assert r.status_code == 503 and r.json()["error"] == "DB_UNAVAILABLE"
    assert r.headers["Retry-After"] == "1"
    assert entry_count(owner_conn, L.id) == before and balance(owner_conn, L.card) == 0
    # 풀이 끊긴 연결을 버리고 다음 요청은 정상
    assert L.owner.post(L.url("/entries"), json=expense(L.card, (12, 1000))).status_code == 201


def test_fault_headers_validated(fresh_ledger):
    L = fresh_ledger
    r = L.owner.post(L.url("/entries"), json=expense(L.card, (12, 1000)), headers={"X-Moa-Pause": "nap:3"})
    assert r.status_code == 422 and r.json()["detail"][0]["field"] == "X-Moa-Pause"


def test_fault_headers_ignored_outside_test_mode(monkeypatch):
    """운영 모드(MOA_TEST_MODE=0)에서는 장애 주입 헤더를 무시한다."""
    from src.api import entries
    from src.config import Settings
    from src.services.journal import NO_FAULTS

    prod = Settings("", "", "", "k" * 32, "prod", test_mode=False)
    monkeypatch.setattr(entries, "get_settings", lambda: prod)
    assert entries.parse_faults("after_lines", "after_lines:30", "repeatable_read") is NO_FAULTS
