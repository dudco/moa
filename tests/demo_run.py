"""시연 리허설: 새로 만든 시드 DB에서 시나리오 SC-01 → SC-12를 HTTP로 차례대로 실행하고 실제 값을 기록한다.

시연 시나리오 문서(docs/plan/…-demo-scenario.md)의 전표 번호·금액과 명세서 Test 시트의 "실제 결과"는
이 스크립트의 출력에서 가져왔다. 시드 직후의 DB에서 한 번만 실행한다(두 번째 실행은 번호가 달라진다).

    docker compose down -v && docker compose up -d            # 빈 DB + 시드
    MOA_TEST_MODE=1 uv run uvicorn src.main:app --port 8000    # SC-09 장애 주입 헤더 때문에 테스트 모드
    uv run python -m tests.demo_run > demo_log.md
"""

from __future__ import annotations

import uuid

from tests import run_concurrent as rc
from tests.run_concurrent import ADMIN, HANEUL, JIMIN, SEOJUN, login

LID, CASH, BANK, CARD = 1, 101, 102, 103


def won(n) -> str:
    return f"{n:,}"


def out(text: str) -> None:
    print(text, flush=True)


def res(r) -> dict:
    try:
        return r.json()
    except ValueError:
        return {}


def line(label: str, r, extra: str = "") -> dict:
    body = res(r)
    if r.status_code >= 400:
        out(f"- {label} → **{r.status_code} {body.get('error')}** {body.get('message', '')} {extra}".rstrip())
    else:
        eid = body.get("new_entry_id") or body.get("entry_id")
        bal = " · ".join(f"{b['name']} {won(b['balance'])}" for b in body.get("balances", []))
        warn = " · ".join(body.get("warnings", []))
        parts = [f"#{eid}" if eid else "", bal, f"⚠ {warn}" if warn else "", extra]
        out(f"- {label} → **{r.status_code}** " + " · ".join(p for p in parts if p))
    return body


def wallets(c, lid=LID) -> dict:
    w = c.get(f"/api/ledgers/{lid}/wallets").json()
    return {"net_worth": w["net_worth"], **{x["name"]: x["balance"] for x in w["wallets"]}}


def exp(wallet, splits, merchant, day="2026-11-08", **kw) -> dict:
    return {"kind": "EXPENSE", "entry_date": day, "wallet_id": wallet, "merchant": merchant,
            "splits": [{"account_id": a, "amount": n} for a, n in splits], **kw}


def main() -> None:
    jimin, seojun, haneul, admin = login(JIMIN), login(SEOJUN), login(HANEUL), login(ADMIN)
    L = lambda p="": f"/api/ledgers/{LID}{p}"  # noqa: E731
    w0 = wallets(jimin)
    out("# 시연 리허설 로그\n")
    out("시드 직후 가계부 1 지갑: " + ", ".join(f"{k} {won(v)}" for k, v in w0.items()))

    # SC-01 ------------------------------------------------------------------------------
    out("\n## SC-01 가입·가계부·지갑\n")
    email = f"demo-{uuid.uuid4().hex[:6]}@example.com"
    new = rc.httpx.Client(base_url=rc.BASE)
    line(f"가입 {email}", new.post("/api/auth/signup", json={"email": email, "password": "moa1234!",
                                                            "display_name": "시연 사용자"}))
    line("Jimin@Example.com 으로 다시 가입", new.post("/api/auth/signup", json={
        "email": "Jimin@Example.com", "password": "moa1234!", "display_name": "x"}))
    line("비밀번호 3자", new.post("/api/auth/signup", json={"email": "x" + email, "password": "abc",
                                                         "display_name": "x"}))
    line("틀린 비밀번호 로그인", new.post("/api/auth/signin", json={"email": email, "password": "wrong-pass"}))
    new.post("/api/auth/signin", json={"email": email, "password": "moa1234!"})
    r = new.post("/api/ledgers", json={"name": "시연 가계부"})
    nl = line("새 가계부", r, f"ledger_id {res(r).get('ledger_id')}")["ledger_id"]
    for name, wt, amt in (("현금 지갑", "CASH", 100_000), ("국민 생활비통장", "BANK", 3_000_000),
                          ("비상금 적금", "SAVINGS", 5_000_000), ("신한카드", "CARD", 0)):
        r = new.post(f"/api/ledgers/{nl}/wallets", json={"name": name, "wallet_type": wt, "opening_balance": amt,
                                                        "opening_date": "2025-01-01"})
        b = res(r)
        line(f"지갑 {name} {won(amt)}", r, f"account {b.get('account_id')}, 기초 전표 #{b.get('opening_entry_id')}")
    for em, role in ((SEOJUN, "EDITOR"), (HANEUL, "VIEWER")):
        line(f"초대 {em} {role}", new.post(f"/api/ledgers/{nl}/members", json={"email": em, "role": role}))
    r = new.post(f"/api/ledgers/{nl}/accounts", json={"name": "반려동물", "account_type": "EXPENSE"})
    pet = line("계정 반려동물", r).get("account_id")
    r = new.post(f"/api/ledgers/{nl}/accounts", json={"name": "사료·간식", "account_type": "EXPENSE", "parent_id": pet})
    snack = line("계정 반려동물 › 사료·간식", r).get("account_id")
    line("3단계 계정 시도", new.post(f"/api/ledgers/{nl}/accounts", json={
        "name": "고양이", "account_type": "EXPENSE", "parent_id": snack}))
    out(f"- 순자산 {won(wallets(new, nl)['net_worth'])}")

    # SC-02 ------------------------------------------------------------------------------
    out("\n## SC-02 지출·수입·분할 (2026-11-08, 가계부 1)\n")
    line("서준 현금 김밥천국 외식 9,000 #회사", seojun.post(L("/entries"), json=exp(
        CASH, [(12, 9000)], "김밥천국", description="점심", tags=["회사"])))
    line("서준 신한카드 쿠팡 생필품 189,000", seojun.post(L("/entries"), json=exp(
        CARD, [(21, 189_000)], "쿠팡", description="에어프라이어")))
    r = jimin.post(L("/entries"), json={"kind": "INCOME", "entry_date": "2026-11-08", "wallet_id": BANK,
                                        "merchant": "당근마켓", "description": "유아 의자 판매",
                                        "splits": [{"account_id": 10, "amount": 45_000}]})
    income_id = line("지민 통장 당근마켓 부수입 45,000", r)["entry_id"]
    line("지민 신한카드 이마트 장보기 32,000 + 생필품 30,000", jimin.post(L("/entries"), json=exp(
        CARD, [(13, 32_000), (21, 30_000)], "이마트", description="주말 장보기")))
    for b in jimin.get(L("/budgets/2026-11-01")).json():
        out(f"  - 예산 {b['account']}: {won(b['spent'])} / {won(b['budget'])} ({b['used_pct']}%) {b['status']}"
            + (" 🔒" if b["is_strict"] else ""))

    # SC-03 ------------------------------------------------------------------------------
    out("\n## SC-03 카드 대금 이체\n")
    s = jimin.get(L("/entries"), params={"from": "2026-10-01", "to": "2026-10-31", "account": CARD,
                                         "kind": "EXPENSE", "size": 1}).json()
    out(f"- 10월 신한카드 지출 검색 → {s['total_count']}건 · 합계 {won(s['total_amount'])}원")
    before = wallets(jimin)
    line(f"이체 통장 → 신한카드 {won(s['total_amount'])}", jimin.post(L("/entries"), json={
        "kind": "TRANSFER", "entry_date": "2026-11-14", "wallet_id": BANK, "to_wallet_id": CARD,
        "amount": s["total_amount"], "description": "10월 카드대금"}))
    after = wallets(jimin)
    out(f"- 순자산 {won(before['net_worth'])} → {won(after['net_worth'])} (같아야 함)")

    # SC-04 ------------------------------------------------------------------------------
    out("\n## SC-04 12월 예산 복사·조정\n")
    r = jimin.post(L("/budgets/2026-12-01/copy-from/2026-11-01"))
    line("[지난달에서 복사]", r, f"copied {res(r).get('copied')}")
    r = jimin.post(L("/budgets/2026-12-01/copy-from/2026-11-01"))
    line("한 번 더 복사", r, f"copied {res(r).get('copied')}")
    line("식비 1,800,000 → 2,000,000", jimin.put(L("/budgets/2026-12-01"), json={"account_id": 1, "amount": 2_000_000}))
    line("경조사·선물 300,000 알림 90%", jimin.put(L("/budgets/2026-12-01"), json={
        "account_id": 8, "amount": 300_000, "alert_ratio": 0.9}))
    line("소분류 외식에 예산", jimin.put(L("/budgets/2026-12-01"), json={"account_id": 12, "amount": 100_000}))
    line("서준이 예산 설정", seojun.put(L("/budgets/2026-12-01"), json={"account_id": 3, "amount": 100_000}))
    out(f"- 12월 예산 {len(jimin.get(L('/budgets/2026-12-01')).json())}행")

    # SC-05 ------------------------------------------------------------------------------
    out("\n## SC-05 검색·보고서\n")
    s = jimin.get(L("/entries"), params={"from": "2026-01-01", "to": "2026-11-30", "q": "스타벅스",
                                         "sort": "amount_desc", "size": 5}).json()
    out(f"- 키워드 스타벅스 (2026-01-01~11-30, 금액↓, 5개씩) → {s['total_count']}건 · {won(s['total_amount'])}원"
        f" · {s['pages']}페이지, 1위 #{s['items'][0]['entry_id']} {won(s['items'][0]['amount'])}" if s["items"] else "")
    params = {"from": "2026-01-01", "to": "2026-11-30", "account": 1, "min": 10_000, "sort": "amount_desc"}
    first = jimin.get(L("/entries"), params={**params, "page": 1}).json()
    seen = []
    for p in range(1, first["pages"] + 1):
        seen += [x["entry_id"] for x in jimin.get(L("/entries"), params={**params, "page": p}).json()["items"]]
    out(f"- 식비(대분류)·1만 원 이상 → {first['total_count']}건 · {won(first['total_amount'])}원, "
        f"페이지 {first['pages']}개 행 합 {len(seen)} · 중복 {len(seen) - len(set(seen))}")
    rep = jimin.get(L("/report"), params={"month": "2026-10-01"}).json()
    oct_ = next(t for t in rep["pnl_trend"] if t["month"].startswith("2026-10"))
    out(f"- 보고서 2026-10: 수익 {won(oct_['revenue'])} · 비용 {won(oct_['expense'])} · 순이익 {won(oct_['net_income'])}"
        f" · 저축률 {oct_['saving_rate_pct']}%")
    out(f"  - 비용 대분류 합 {won(sum(b['amount'] for b in rep['expense_breakdown']))} · 구성원 합 "
        f"{won(sum(m['total'] for m in rep['members']))} · 1위 {rep['expense_breakdown'][0]['account']} "
        f"{won(rep['expense_breakdown'][0]['amount'])}")
    out(f"  - 재무상태 순자산(원장 계산) {won(next(x['amount'] for x in rep['balance_sheet']['rows'] if x['label'].startswith('순자산')))}")
    now_rep = jimin.get(L("/report"), params={"month": "2026-12-01"}).json()
    out(f"- 오늘 기준 재무상태 순자산 {won(next(x['amount'] for x in now_rep['balance_sheet']['rows'] if x['label'].startswith('순자산')))}"
        f" = 지갑 목록 순자산 {won(wallets(jimin)['net_worth'])}")
    line("하늘(VIEWER)이 지출 직접 전송", haneul.post(L("/entries"), json=exp(CASH, [(14, 4500)], "메가커피")))

    # SC-06 ------------------------------------------------------------------------------
    out("\n## SC-06 정기 거래 실행기\n")
    b0 = wallets(jimin)["국민 생활비통장"]
    r = admin.post("/api/admin/recurring/run", params={"date": "2026-11-15"})
    line("관리자 [지금 실행] 2026-11-15", r, f"생성 {res(r).get('created')} "
         + ", ".join(f"#{e['entry_id']} {e['description']}" for e in res(r).get("entries", [])))
    rs = rc.together([(admin, "POST", "/api/admin/recurring/run", {"params": {"date": "2026-11-25"}})] * 2)
    for i, x in enumerate(rs, 1):
        line(f"실행기 {i} (동시) 2026-11-25", x, f"생성 {res(x).get('created')} "
             + ", ".join(f"#{e['entry_id']} {e['description']}" for e in res(x).get("entries", [])))
    r = admin.post("/api/admin/recurring/run", params={"date": "2026-11-25"})
    line("다시 실행", r, f"생성 {res(r).get('created')}")
    out(f"- 통장 {won(b0)} → {won(wallets(jimin)['국민 생활비통장'])}")
    line("지민이 실행 요청", jimin.post("/api/admin/recurring/run", params={"date": "2026-11-25"}))

    # SC-07 / 08 / 10 / TEST-21·23 (새 가계부에서) -----------------------------------------
    out("\n## SC-07·08·10, TEST-21·23 동시성 (tests/run_concurrent.py, 새 가계부)\n```")
    for name in ("cash", "strict", "double-submit", "copy", "cross-transfer"):
        print(f"[{name}]", flush=True)
        rc.SCENARIOS[name]()
    print("[amend]", flush=True)
    rc.sc_amend(None)
    out("```")

    # SC-09 ------------------------------------------------------------------------------
    out("\n## SC-09 롤백\n")
    w = wallets(jimin)
    n0 = jimin.get(L("/entries"), params={"from": "2000-01-01", "to": "2999-12-31", "size": 1}).json()["total_count"]
    line("(a) 태그 '이사 준비'(공백)", jimin.post(L("/entries"), json=exp(
        BANK, [(21, 32_000)], "다이소", day="2026-11-16", tags=["집꾸미기", "이사 준비"])))
    line("(b) 서버가 차변을 1,000원 적게 (X-Moa-Fault: unbalanced)", jimin.post(
        L("/entries"), json=exp(CARD, [(12, 8000)], "버거킹", day="2026-11-16"), headers={"X-Moa-Fault": "unbalanced"}))
    line("(c) 라인 INSERT 직후 서버 예외 (after_lines)", jimin.post(
        L("/entries"), json=exp(CARD, [(12, 8000)], "버거킹", day="2026-11-16"), headers={"X-Moa-Fault": "after_lines"}))
    n1 = jimin.get(L("/entries"), params={"from": "2000-01-01", "to": "2999-12-31", "size": 1}).json()["total_count"]
    out(f"- 잔액·전표 수 그대로: {wallets(jimin) == w} (전표 {n0} → {n1})")

    # SC-10 c ----------------------------------------------------------------------------
    out("\n## SC-10 (c) 취소\n")
    line(f"수입 #{income_id} 취소", jimin.post(L(f"/entries/{income_id}/cancel")))
    line(f"#{income_id} 다시 취소", jimin.post(L(f"/entries/{income_id}/cancel")))

    # SC-11 ------------------------------------------------------------------------------
    out("\n## SC-11 권한·입력 검증\n")
    line("서준(EDITOR) 지갑 추가", seojun.post(L("/wallets"), json={"name": "몰래 지갑", "wallet_type": "CASH",
                                                                 "opening_balance": 0, "opening_date": "2026-11-01"}))
    line("서준(EDITOR) 구성원 추가", seojun.post(L("/members"), json={"email": "minho@example.com", "role": "VIEWER"}))
    line("지민이 남의 가계부 2 조회", jimin.get("/api/ledgers/2/entries"))
    line("지민이 가계부 2 지갑(201)으로 지출", jimin.post(L("/entries"), json=exp(201, [(12, 1000)], "x")))
    line("금액 −5,000", jimin.post(L("/entries"), json=exp(CASH, [(12, -5000)], "x")))
    line("쿠키 없이 지출", rc.httpx.Client(base_url=rc.BASE).post(L("/entries"), json=exp(CASH, [(12, 1000)], "x")))
    line("sort=amount; DROP TABLE x · size=500", jimin.get(L("/entries"), params={"sort": "amount; DROP TABLE x",
                                                                                   "size": 500}))
    line("OWNER 역할로 초대", jimin.post(L("/members"), json={"email": "minho@example.com", "role": "OWNER"}))

    # SC-12 ------------------------------------------------------------------------------
    out("\n## SC-12 시스템 계정·정합성\n")
    line("지민이 시스템 계정 추가", jimin.post("/api/admin/accounts", json={"name": "보험", "account_type": "EXPENSE",
                                                                       "parent_id": 6}))
    r = admin.post("/api/admin/accounts", json={"name": "보험", "account_type": "EXPENSE", "parent_id": 6})
    line("관리자 건강·의료 › 보험", r, f"account {res(r).get('account_id')}")
    i = admin.get("/api/admin/integrity").json()
    out(f"- 정합성 점검: 잔액 불일치 {len(i['balance_mismatches'])} · 불균형 전표 {len(i['unbalanced_entries'])}"
        f" · 시산표 합계 행 차이 {[t['diff'] for t in i['trial_balance'] if t['type'] == '합계']}")
    line("지민이 정합성 점검", jimin.get("/api/admin/integrity"))
    out("\n최종 가계부 1 지갑: " + ", ".join(f"{k} {won(v)}" for k, v in wallets(jimin).items()))


if __name__ == "__main__":
    main()
