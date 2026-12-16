"""FEAT-07~10: 거래 검색, 예산 설정·복사·현황, 보고서 (TEST-17·20·21 일부, SC-04·05)."""

from __future__ import annotations

from .test_concurrency import run_together
from .test_entries import expense


def _post(L, body, client=None) -> int:
    r = (client or L.owner).post(L.url("/entries"), json=body)
    assert r.status_code == 201, r.text
    return r.json()["entry_id"]


def test_search_filters(fresh_ledger, client):
    L = fresh_ledger
    a = _post(L, expense(L.card, (12, 9000), merchant="스타벅스 강남", tags=["회사"], entry_date="2026-10-03"))
    b = _post(L, expense(L.card, (13, 32000), (21, 18000), merchant="이마트", entry_date="2026-10-05"))
    c = _post(L, expense(L.cash, (14, 4500), merchant="100%_카페", entry_date="2026-10-05"), L.editor)
    d = _post(L, {"kind": "INCOME", "entry_date": "2026-10-10", "wallet_id": L.bank,
                  "splits": [{"account_id": 10, "amount": 45000}], "description": "스타벅스 쿠폰 판매"})
    t = _post(L, {"kind": "TRANSFER", "entry_date": "2026-10-11", "wallet_id": L.bank, "to_wallet_id": L.card,
                  "amount": 59000})
    x = _post(L, expense(L.card, (12, 1000), entry_date="2026-10-12"))
    assert L.owner.post(L.url(f"/entries/{x}/cancel")).status_code == 201          # 취소 전표·역분개는 숨김

    def ids(**params):
        r = L.viewer.get(L.url("/entries"), params={"from": "2026-10-01", "to": "2026-10-31", **params})
        assert r.status_code == 200, r.text
        return [i["entry_id"] for i in r.json()["items"]], r.json()

    assert ids()[0] == [t, d, c, b, a]
    assert ids(sort="date_asc")[0] == [a, b, c, d, t]
    assert ids(sort="amount_desc")[0] == [t, b, d, a, c]
    assert ids(kind="EXPENSE")[0] == [c, b, a]
    assert ids(account=1)[0] == [c, b, a]                      # 대분류 식비 → 외식·장보기·카페 포함
    assert ids(account=21)[0] == [b]
    assert ids(account=L.card)[0] == [t, b, a]                 # 지갑으로도 거름
    assert ids(min=10000, max=50000)[0] == [d, b]
    assert ids(q="스타벅스")[0] == [d, a]                      # 가맹점 + 메모
    assert ids(q="%_")[0] == [c]                               # %·_ 는 글자 그대로
    assert ids(q="%")[0] == [c]
    assert ids(tag="회사")[0] == [a]
    items, body = ids(size=2, page=2)
    assert items == [c, b] and body["total_count"] == 5 and body["pages"] == 3
    assert body["total_amount"] == 9000 + 50000 + 4500 + 45000 + 59000
    first = ids(kind="EXPENSE")[1]["items"][1]
    assert first["debit_accounts"] == "장보기 / 생필품" and first["credit_accounts"] == "카드"
    assert first["created_by"] == "김지민"

    r = L.viewer.get(L.url("/entries"), params={"sort": "amount; DROP TABLE x", "size": 500})
    assert r.status_code == 422 and {e["field"] for e in r.json()["detail"]} == {"sort", "size"}
    assert L.viewer.get(L.url("/entries"), params={"from": "2026-10-31", "to": "2026-10-01"}).status_code == 422
    assert client.get(L.url("/entries")).status_code == 401


def test_budget_set_copy_status(fresh_ledger, app):
    """SC-04: upsert 201/200, 소분류·수익 계정 422, EDITOR 403, 복사 두 번·동시."""
    L = fresh_ledger
    put = lambda body, c=L.owner, m="2026-11-01": c.put(L.url(f"/budgets/{m}"), json=body)  # noqa: E731
    r = put({"account_id": 1, "amount": 100000})
    assert r.status_code == 201 and r.json()["inserted"] is True
    bid = r.json()["budget_id"]
    r = put({"account_id": 1, "amount": 50000, "alert_ratio": 0.9})
    assert r.status_code == 200 and r.json() == {"budget_id": bid, "inserted": False}
    assert put({"account_id": None, "amount": 300000}).status_code == 201         # 월 전체
    assert put({"amount": 400000}).status_code == 200                            # 월 전체는 하나뿐
    assert put({"account_id": 5, "amount": 20000, "is_strict": True}, m="2026-11-17").status_code == 201

    r = put({"account_id": 12, "amount": 1})
    assert r.status_code == 422 and r.json()["message"].startswith("예산은 비용 대분류에만 설정할 수 있습니다")
    r = put({"account_id": 9, "amount": 1})
    assert r.status_code == 422 and r.json()["message"] == "예산은 비용 계정에만 설정할 수 있습니다"
    r = put({"account_id": 3, "amount": 1}, c=L.editor)
    assert r.status_code == 403 and "budget" in r.json()["detail"]["db"]
    assert put({"account_id": 3, "amount": 1, "alert_ratio": 1.5}).status_code == 422

    _post(L, expense(L.card, (12, 46000)))
    rows = {x["account"]: x for x in L.viewer.get(L.url("/budgets/2026-11-01")).json()}
    assert rows["식비"] == {"budget_id": bid, "account_id": 1, "account": "식비", "budget": 50000, "spent": 46000,
                          "remaining": 4000, "used_pct": 92.0, "is_strict": False, "alert_ratio": 0.9,
                          "status": "WARN"}
    assert rows["월 전체"]["spent"] == 46000 and rows["월 전체"]["status"] == "OK"
    assert rows["문화·여가"]["is_strict"] is True

    # TEST-21: 복사 동시 2회 → 합계 3, 중복 없음 / 다시 복사 0
    r = run_together(app, [(L.owner, "post", L.url("/budgets/2026-12-01/copy-from/2026-11-01"), {})] * 2)
    assert [x.status_code for x in r] == [200, 200]
    assert sorted(x.json()["copied"] for x in r) == [0, 3]
    assert L.owner.post(L.url("/budgets/2026-12-01/copy-from/2026-11-01")).json() == {"copied": 0}
    assert len(L.owner.get(L.url("/budgets/2026-12-01")).json()) == 3
    assert L.editor.post(L.url("/budgets/2027-01-01/copy-from/2026-11-01")).status_code == 403


def test_report(fresh_ledger):
    """SC-05: 손익 추이 6개월, 비용 비중·전월 대비, 구성원별, 태그별, 재무상태(기준일 잔액)."""
    L = fresh_ledger
    L.owner.put(L.url("/budgets/2026-10-01"), json={"amount": 2_000_000})
    _post(L, {"kind": "INCOME", "entry_date": "2026-10-25", "wallet_id": L.bank,
              "splits": [{"account_id": 26, "amount": 200_000}]})
    _post(L, expense(L.card, (12, 30000), (13, 20000), tags=["회사"], entry_date="2026-10-03"))
    _post(L, expense(L.bank, (22, 100_000), tags=["여행"], entry_date="2026-10-20"), L.editor)
    _post(L, expense(L.card, (12, 10000), entry_date="2026-09-15"))
    _post(L, {"kind": "TRANSFER", "entry_date": "2026-10-28", "wallet_id": L.bank, "to_wallet_id": L.card,
              "amount": 50000})
    _post(L, expense(L.cash, (12, 7000), entry_date="2026-11-02"))           # 보고서 달 이후 → 재무상태에서 제외

    r = L.viewer.get(L.url("/report"), params={"month": "2026-10-15"})
    assert r.status_code == 200, r.text
    rep = r.json()
    assert rep["month"] == "2026-10"
    assert [t["month"] for t in rep["pnl_trend"]] == ["2026-05", "2026-06", "2026-07", "2026-08", "2026-09", "2026-10"]
    oct_ = rep["pnl_trend"][-1]
    assert oct_ == {"month": "2026-10", "revenue": 200_000, "expense": 150_000, "net_income": 50_000,
                    "saving_rate_pct": 25.0, "total_budget": 2_000_000}
    assert rep["pnl_trend"][-2]["expense"] == 10_000 and rep["pnl_trend"][-2]["saving_rate_pct"] is None

    assert rep["expense_breakdown"] == [
        {"rank": 1, "account": "문화·여가", "entries": 1, "amount": 100_000, "share_pct": 66.7,
         "prev_amount": 0, "diff": 100_000},
        {"rank": 2, "account": "식비", "entries": 1, "amount": 50_000, "share_pct": 33.3,
         "prev_amount": 10_000, "diff": 40_000}]
    members = {m["name"]: m for m in rep["members"]}
    assert members["박서준"]["total"] == 100_000 and members["김지민"]["max_amount"] == 30000
    assert members["김하늘"] == {"name": "김하늘", "role": "VIEWER", "entries": 0, "total": 0, "max_amount": None}
    assert {t["tag"]: t["total"] for t in rep["tags"]} == {"여행": 100_000, "회사": 50_000}

    sheet = rep["balance_sheet"]
    assert sheet["as_of"] == "2026-10-31"
    rows = {x["label"]: x["amount"] for x in sheet["rows"]}
    # fresh_ledger의 기초 잔액 전표는 2026-11-01이라 10월 말 기준에는 없다 (현금은 원장이 없어 행도 없음)
    assert "현금" not in rows and rows["통장"] == 200_000 - 100_000 - 50_000
    assert rows["카드"] == 10_000 + 50_000 - 50_000 and rows["LIABILITY 합계"] == 10_000
    assert rows["순자산 (자산 − 부채)"] == rows["ASSET 합계"] - rows["LIABILITY 합계"]
    assert sheet["rows"][-1]["label"] == "순자산 (자산 − 부채)"


def test_report_timeout(fresh_ledger, monkeypatch):
    """5초(테스트에서는 100ms)를 넘으면 503 TIMEOUT + Retry-After."""
    from src.services import report

    monkeypatch.setattr(report, "STATEMENT_TIMEOUT", "100ms")
    real = report.get_pnl_trend

    def slow(cur, *a):
        cur.execute("SELECT pg_sleep(1)")
        return real(cur, *a)

    monkeypatch.setattr(report, "get_pnl_trend", slow)
    r = fresh_ledger.owner.get(fresh_ledger.url("/report"), params={"month": "2026-10-01"})
    assert r.status_code == 503 and r.json()["error"] == "TIMEOUT"
    assert r.headers["Retry-After"] == "1"
