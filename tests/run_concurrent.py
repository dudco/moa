"""실제 서버를 대상으로 동시 요청을 재현하는 시연 도구 (시나리오 SC-04·06·07·08·10, TEST-06·07·10·14·22·23).

서버를 테스트 모드로 띄운 뒤 실행한다 (X-Moa-Pause 헤더를 쓰는 strict 시나리오 때문):

    MOA_TEST_MODE=1 uv run uvicorn src.main:app --port 8000
    uv run python tests/run_concurrent.py cash            # 또는 strict | amend [전표 id] | double-submit
                                                          #      | copy | recurring | cross-transfer | all

사용자별로 로그인한 httpx 클라이언트가 threading.Barrier 뒤에서 동시에 요청을 보낸다.
amend 를 빼면 매번 새 가계부(지민 OWNER · 서준 EDITOR · 하늘 VIEWER, 현금 10,000 · 통장 1,000,000 · 카드 0)를
만들어서 하므로 몇 번이든 다시 실행할 수 있다. 결과가 기대와 다르면 종료 코드 1.
"""

from __future__ import annotations

import argparse
import os
import sys
import threading
import uuid
from collections import Counter
from dataclasses import dataclass

import httpx2 as httpx

BASE = os.environ.get("MOA_URL", "http://localhost:8000")
PASSWORD = "moa1234!"
JIMIN, SEOJUN, HANEUL, ADMIN = "jimin@example.com", "seojun@example.com", "haneul@example.com", "admin@moa.local"
DAY, MONTH = "2026-11-14", "2026-11-01"
# 시스템 계정 (0003_seed.sql): 비용 대분류 5 문화·여가, 소분류 12 외식 · 14 카페·간식 · 23 구독·OTT · 24 영화·공연, 수익 26 정기급여
EAT_OUT, CAFE, CULTURE, OTT, MOVIE, SALARY = 12, 14, 5, 23, 24, 26

failed = False


def login(email: str) -> httpx.Client:
    c = httpx.Client(base_url=BASE, timeout=60)
    r = c.post("/api/auth/signin", json={"email": email, "password": PASSWORD})
    if r.status_code != 200:
        sys.exit(f"{email} 로그인 실패: {r.status_code} {r.text} — 서버({BASE})와 시드 데이터를 확인하세요")
    return c


def clone(c: httpx.Client) -> httpx.Client:
    return httpx.Client(base_url=BASE, timeout=60, cookies=dict(c.cookies))


def together(calls: list[tuple]) -> list[httpx.Response]:
    """calls: [(로그인한 클라이언트, method, url, kwargs)] → 같은 순간에 보낸 응답 목록."""
    barrier = threading.Barrier(len(calls))
    out: list = [None] * len(calls)

    def worker(i, src, method, url, kw):
        with clone(src) as c:
            barrier.wait()
            try:
                out[i] = c.request(method, url, **kw)
            except httpx.HTTPError as e:      # 연결 끊김 등
                out[i] = e

    ts = [threading.Thread(target=worker, args=(i, *call)) for i, call in enumerate(calls)]
    for t in ts:
        t.start()
    for t in ts:
        t.join(120)
    return out


def show(label: str, r) -> None:
    if isinstance(r, Exception):
        print(f"  {label}: 연결 오류 {r!r}")
        return
    body = r.json() if r.headers.get("content-type", "").startswith("application/json") else r.text
    if isinstance(body, dict):
        keep = {k: body[k] for k in ("entry_id", "new_entry_id", "reversal_entry_id", "error", "message", "detail",
                                     "warnings", "replayed", "copied", "created", "skipped") if k in body}
        if "balances" in body:
            keep["balances"] = {b["name"]: b["balance"] for b in body["balances"]}
        body = keep
    print(f"  {label}: {r.status_code} {body}")


def check(ok: bool, what: str) -> None:
    global failed
    print(f"  {'✔' if ok else '✘'} {what}")
    failed |= not ok


@dataclass
class Env:
    id: int
    owner: httpx.Client
    editor: httpx.Client
    viewer: httpx.Client
    cash: int
    bank: int
    card: int

    def url(self, path: str = "") -> str:
        return f"/api/ledgers/{self.id}{path}"

    def balances(self) -> dict[int, int]:
        return {w["account_id"]: w["balance"] for w in self.owner.get(self.url("/wallets")).json()["wallets"]}

    def entry_count(self) -> int:
        r = self.owner.get(self.url("/entries"), params={"from": "2000-01-01", "to": "2999-12-31", "size": 1})
        return r.json()["total_count"]


def new_ledger(name: str) -> Env:
    owner, editor, viewer = login(JIMIN), login(SEOJUN), login(HANEUL)
    r = owner.post("/api/ledgers", json={"name": f"[동시성] {name} {uuid.uuid4().hex[:4]}"})
    lid = r.json()["ledger_id"]
    for email, role in ((SEOJUN, "EDITOR"), (HANEUL, "VIEWER")):
        owner.post(f"/api/ledgers/{lid}/members", json={"email": email, "role": role}).raise_for_status()
    ids = []
    for wname, wtype, amount in (("현금", "CASH", 10_000), ("통장", "BANK", 1_000_000), ("카드", "CARD", 0)):
        r = owner.post(f"/api/ledgers/{lid}/wallets", json={"name": wname, "wallet_type": wtype,
                                                            "opening_balance": amount, "opening_date": MONTH})
        r.raise_for_status()
        ids.append(r.json()["account_id"])
    print(f"  새 가계부 #{lid}: 현금 #{ids[0]} 10,000 · 통장 #{ids[1]} 1,000,000 · 카드 #{ids[2]} 0")
    return Env(lid, owner, editor, viewer, *ids)


def expense(wallet: int, account: int, amount: int, merchant: str, day: str = DAY) -> dict:
    return {"kind": "EXPENSE", "entry_date": day, "wallet_id": wallet, "merchant": merchant,
            "splits": [{"account_id": account, "amount": amount}]}


# --- 시나리오 ---------------------------------------------------------------------------

def sc_cash() -> None:
    """SC-07 / TEST-06: 현금 10,000원에 7,000원 지출 2건 동시 → 1건만 성공, 잔액 3,000."""
    L = new_ledger("cash")
    before = L.entry_count()
    r = together([(L.owner, "POST", L.url("/entries"), {"json": expense(L.cash, EAT_OUT, 7000, "김밥천국")}),
                  (L.editor, "POST", L.url("/entries"), {"json": expense(L.cash, CAFE, 7000, "메가커피")})])
    show("지민", r[0]), show("서준", r[1])
    check(sorted(x.status_code for x in r) == [201, 409], "한 건 201, 다른 건 409")
    check(any(x.status_code == 409 and x.json()["error"] == "INSUFFICIENT_BALANCE" for x in r),
          "지는 쪽 오류 INSUFFICIENT_BALANCE")
    check(L.balances()[L.cash] == 3000, f"현금 잔액 3,000 (실제 {L.balances()[L.cash]:,})")
    check(L.entry_count() == before + 1, "전표는 1개만 늘어남")


def sc_strict() -> None:
    """SC-08 / TEST-07: 엄격 예산 잔여 20,000원에 15,000원 2건 동시 → 1건만 성공."""
    L = new_ledger("strict")
    L.owner.put(L.url(f"/budgets/{MONTH}"), json={"account_id": CULTURE, "amount": 100_000,
                                                  "is_strict": True}).raise_for_status()
    show("준비 (80,000 지출)", L.owner.post(L.url("/entries"), json=expense(L.bank, OTT, 80_000, "넷플릭스 연간")))
    r = together([
        (L.owner, "POST", L.url("/entries"),
         {"json": expense(L.card, OTT, 15_000, "디즈니+"), "headers": {"X-Moa-Pause": "before_commit:1.0"}}),
        (L.editor, "POST", L.url("/entries"), {"json": expense(L.bank, MOVIE, 15_000, "CGV")})])
    show("지민 (커밋 전 1초 멈춤)", r[0]), show("서준", r[1])
    check(sorted(x.status_code for x in r) == [201, 409], "한 건 201, 다른 건 409")
    check(any(x.status_code == 409 and x.json()["error"] == "BUDGET_EXCEEDED" for x in r),
          "지는 쪽 오류 BUDGET_EXCEEDED (헤더가 무시되면 서버가 테스트 모드가 아닌 것)")
    rows = {b["account_id"]: b for b in L.owner.get(L.url(f"/budgets/{MONTH}")).json()}
    check(rows[CULTURE]["spent"] == 95_000, f"문화·여가 사용액 95,000 (실제 {rows[CULTURE]['spent']:,})")


def sc_amend(entry_id: int | None) -> None:
    """SC-10 (a) / TEST-10: 같은 전표를 두 사람이 동시에 수정 → 1명만 성공, 역분개 1개."""
    if entry_id:
        owner, editor = login(JIMIN), login(SEOJUN)
        ledger = next(lg["ledger_id"] for lg in owner.get("/api/ledgers").json()
                      if owner.get(f"/api/ledgers/{lg['ledger_id']}/entries/{entry_id}").status_code == 200)
        L = Env(ledger, owner, editor, owner, 0, 0, 0)
        detail = owner.get(L.url(f"/entries/{entry_id}")).json()
        wallet = next(x["account_id"] for x in detail["lines"] if x["credit"] > 0)
        account = next(x["account_id"] for x in detail["lines"] if x["debit"] > 0)
        day = detail["entry_date"]
    else:
        L = new_ledger("amend")
        r = L.owner.post(L.url("/entries"), json=expense(L.card, EAT_OUT, 48_000, "아웃백"))
        entry_id, wallet, account, day = r.json()["entry_id"], L.card, EAT_OUT, DAY
        print(f"  원 전표 #{entry_id} (48,000)")
    body = lambda amount, memo: {**expense(wallet, account, amount, "아웃백", day), "description": memo}  # noqa: E731
    r = together([(L.owner, "POST", L.url(f"/entries/{entry_id}/amend"), {"json": body(52_000, "금액 정정")}),
                  (L.editor, "POST", L.url(f"/entries/{entry_id}/amend"), {"json": body(24_000, "반반 나눔")})])
    show("지민 52,000", r[0]), show("서준 24,000", r[1])
    check(sorted(x.status_code for x in r) == [201, 409], "한 건 201, 다른 건 409")
    check(any(x.status_code == 409 and x.json()["error"] in ("ALREADY_AMENDED", "NOT_EDITABLE") for x in r),
          "지는 쪽 오류 ALREADY_AMENDED 또는 NOT_EDITABLE")
    d = L.owner.get(L.url(f"/entries/{entry_id}")).json()
    print(f"  원 전표 상태: reversed_by={d.get('reversed_by')} amended_by={d.get('amended_by')}")
    check(d.get("reversed_by") is not None, "원 전표에 역분개가 정확히 1개")


def sc_double_submit() -> None:
    """SC-10 (b) / TEST-14: 같은 Idempotency-Key로 [저장] 연타 → 201 + 200(replayed), 전표 1개."""
    L = new_ledger("double-submit")
    key = str(uuid.uuid4())
    before = L.entry_count()
    call = (L.editor, "POST", L.url("/entries"),
            {"json": expense(L.card, CAFE, 4500, "메가커피"), "headers": {"Idempotency-Key": key}})
    r = together([call, call, call])
    for i, x in enumerate(r, 1):
        show(f"{i}번째 클릭", x)
    codes = sorted(x.status_code for x in r)
    check(codes == [200, 200, 201], f"201 한 번 + 200 replay 두 번 (실제 {codes})")
    check(len({x.json()["entry_id"] for x in r}) == 1, "모두 같은 전표 번호")
    check(L.entry_count() == before + 1 and L.balances()[L.card] == 4500, "전표 1개, 카드 4,500")


def sc_copy() -> None:
    """SC-04 / TEST-22 일부: 지난달 예산 복사를 두 번 동시에 → 중복 없이 한 번만 복사."""
    L = new_ledger("copy")
    for acc, amount in ((None, 2_000_000), (1, 600_000), (5, 300_000)):
        L.owner.put(L.url(f"/budgets/{MONTH}"), json={"account_id": acc, "amount": amount}).raise_for_status()
    url = L.url("/budgets/2026-12-01/copy-from/2026-11-01")
    r = together([(L.owner, "POST", url, {}), (L.owner, "POST", url, {})])
    show("첫 번째 탭", r[0]), show("두 번째 탭", r[1])
    copied = sorted(x.json()["copied"] for x in r if x.status_code == 200)
    check(all(x.status_code == 200 for x in r), "둘 다 200 (오류 없음)")
    check(copied == [0, 3], f"한쪽만 3건 복사, 다른 쪽 0건 (실제 {copied})")
    check(len(L.owner.get(L.url("/budgets/2026-12-01")).json()) == 3, "12월 예산 3행 (중복 없음)")


def sc_recurring() -> None:
    """SC-06 / TEST-22: 실행기(cron)와 운영자 [지금 실행]이 동시에 → 회차당 전표 1개."""
    L = new_ledger("recurring")
    rule = {"kind": "INCOME", "wallet_id": L.bank, "account_id": SALARY, "amount": 3_000_000,
            "day_of_month": 25, "start_month": MONTH, "description": "동시성 월급"}
    r = L.owner.post(L.url("/recurring-rules"), json=rule)
    r.raise_for_status()
    rid = r.json()["recurring_id"]
    admin = login(ADMIN)
    before = L.entry_count()
    r = together([(admin, "POST", "/api/admin/recurring/run", {"params": {"date": "2026-11-25"}}),
                  (admin, "POST", "/api/admin/recurring/run", {"params": {"date": "2026-11-25"}})])
    show("실행기 A", r[0]), show("실행기 B", r[1])
    mine = [e for x in r if x.status_code == 200 for e in x.json()["entries"] if e["rule"] == rid]
    check(all(x.status_code == 200 for x in r), "둘 다 200")
    check(len(mine) == 1, f"규칙 #{rid}의 11-25 회차 전표 1개 (실제 {len(mine)})")
    check(L.entry_count() == before + 1, "가계부 전표도 1개만 늘어남")
    again = admin.post("/api/admin/recurring/run", params={"date": "2026-11-25"}).json()
    check(not [e for e in again["entries"] if e["rule"] == rid], "다시 실행해도 새로 만들지 않음")


def sc_cross_transfer() -> None:
    """TEST-23: 통장→카드, 카드→통장 이체 40쌍(80건) 동시 → 모두 성공, 교착 없음, 잔액 그대로."""
    L = new_ledger("cross-transfer")
    L.owner.post(L.url("/entries"), json=expense(L.card, EAT_OUT, 40_000, "카드 사용")).raise_for_status()
    b0 = L.balances()
    calls = []
    for _ in range(40):
        for src, dst, who in ((L.bank, L.card, L.owner), (L.card, L.bank, L.editor)):
            calls.append((who, "POST", L.url("/entries"),
                          {"json": {"kind": "TRANSFER", "entry_date": DAY, "wallet_id": src,
                                    "to_wallet_id": dst, "amount": 1000}}))
    r = together(calls)
    codes = Counter(x.status_code if not isinstance(x, Exception) else "error" for x in r)
    print(f"  응답 코드: {dict(codes)}")
    for x in [x for x in r if isinstance(x, Exception) or x.status_code != 201][:3]:
        show("실패 예", x)
    check(codes == {201: 80}, "80건 모두 201 (교착 40P01·503 없음)")
    b1 = L.balances()
    check((b1[L.bank], b1[L.card]) == (b0[L.bank], b0[L.card]),
          f"통장 {b1[L.bank]:,} · 카드 {b1[L.card]:,} 그대로")


SCENARIOS = {"cash": sc_cash, "strict": sc_strict, "amend": sc_amend, "double-submit": sc_double_submit,
             "copy": sc_copy, "recurring": sc_recurring, "cross-transfer": sc_cross_transfer}


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("scenario", choices=[*SCENARIOS, "all"])
    p.add_argument("entry_id", nargs="?", type=int, help="amend: 수정할 기존 전표 번호 (없으면 새로 만듦)")
    a = p.parse_args(argv)
    names = list(SCENARIOS) if a.scenario == "all" else [a.scenario]
    for name in names:
        print(f"\n== {name}: {SCENARIOS[name].__doc__.splitlines()[0]}")
        if name == "amend":
            sc_amend(a.entry_id)
        else:
            SCENARIOS[name]()
    print("\n결과:", "실패가 있습니다" if failed else "모두 기대대로")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
