"""migrations/0003_seed.sql 생성기.

결정적(random.seed 고정)으로 시나리오 2장의 시드 데이터를 만든다.
  사용자 5 · 가계부 2 · 계정 36 · 전표 2,680 / 라인 5,360 · 예산 138 · 정기 규칙 4
가계부 1의 전표는 2025-01-01 ~ 2026-11-07. 지갑 잔액·엄격 예산은 생성 중에 흉내 내서
DB 트리거가 거부하지 않는 데이터만 만든다 (잔액 ≥ 0, 문화·여가 월 1,400,000원 이하).

실행: uv run --with argon2-cffi python tools/gen_seed.py > migrations/0003_seed.sql
"""

from __future__ import annotations

import calendar
import random
import sys
from dataclasses import dataclass, field
from datetime import date, timedelta

from argon2 import PasswordHasher

random.seed(20261130)
SEED_PASSWORD = "moa1234!"
END = date(2026, 11, 7)
TOTAL_ENTRIES = 2680
LEDGER2_ENTRIES = 20

# --- 계정 -------------------------------------------------------------------
# (id, ledger, parent, name, type, wallet, sort)
SYSTEM_ACCOUNTS = [
    (1, None, None, "식비", "EXPENSE", None, 1), (2, None, None, "주거·통신", "EXPENSE", None, 2),
    (3, None, None, "교통", "EXPENSE", None, 3), (4, None, None, "생활·쇼핑", "EXPENSE", None, 4),
    (5, None, None, "문화·여가", "EXPENSE", None, 5), (6, None, None, "건강·의료", "EXPENSE", None, 6),
    (7, None, None, "교육", "EXPENSE", None, 7), (8, None, None, "경조사·선물", "EXPENSE", None, 8),
    (9, None, None, "급여", "REVENUE", None, 1), (10, None, None, "부수입", "REVENUE", None, 2),
    (11, None, None, "금융수입", "REVENUE", None, 3),
    (12, None, 1, "외식", "EXPENSE", None, 1), (13, None, 1, "장보기", "EXPENSE", None, 2),
    (14, None, 1, "카페·간식", "EXPENSE", None, 3),
    (15, None, 2, "관리비", "EXPENSE", None, 1), (16, None, 2, "통신비", "EXPENSE", None, 2),
    (17, None, 3, "대중교통", "EXPENSE", None, 1), (18, None, 3, "택시", "EXPENSE", None, 2),
    (19, None, 3, "주유·주차", "EXPENSE", None, 3),
    (20, None, 4, "의류·미용", "EXPENSE", None, 1), (21, None, 4, "생필품", "EXPENSE", None, 2),
    (22, None, 5, "여행", "EXPENSE", None, 1), (23, None, 5, "구독·OTT", "EXPENSE", None, 2),
    (24, None, 5, "영화·공연", "EXPENSE", None, 3),
    (25, None, 6, "병원·약국", "EXPENSE", None, 1),
    (26, None, 9, "정기급여", "REVENUE", None, 1), (27, None, 9, "상여금", "REVENUE", None, 2),
    (28, None, 11, "이자", "REVENUE", None, 1),
]
LEDGER_ACCOUNTS = [
    (101, 1, None, "현금 지갑", "ASSET", "CASH", 1), (102, 1, None, "국민 생활비통장", "ASSET", "BANK", 2),
    (103, 1, None, "신한카드", "LIABILITY", "CARD", 3), (104, 1, None, "비상금 적금", "ASSET", "SAVINGS", 4),
    (105, 1, None, "기초 순자산", "EQUITY", None, 99),
    (201, 2, None, "민호 현금", "ASSET", "CASH", 1), (202, 2, None, "토스뱅크", "ASSET", "BANK", 2),
    (203, 2, None, "기초 순자산", "EQUITY", None, 99),
]
ACC = {a[0]: a for a in SYSTEM_ACCOUNTS + LEDGER_ACCOUNTS}
CASH, BANK, CARD, SAVINGS, EQUITY = 101, 102, 103, 104, 105
TOP = {a[0]: (a[2] or a[0]) for a in SYSTEM_ACCOUNTS}
STRICT_TOP, STRICT_LIMIT = 5, 1_400_000

TAGS = ["회사", "여행", "경조사", "명절", "데이트", "병원"]

# 무작위 지출 템플릿: (계정, 가중치, 최소, 최대, 단위, 가맹점들, 지갑 선호, 태그 후보)
EXPENSE_TEMPLATES = [
    (12, 22, 7000, 60000, 500, ["김밥천국", "교촌치킨", "본죽", "명륜진사갈비", "써브웨이", "홍콩반점"], "mixed", ["회사", "데이트"]),
    (13, 14, 15000, 160000, 100, ["이마트", "홈플러스", "쿠팡", "마켓컬리", "동네마트"], "card", []),
    (14, 20, 3000, 12000, 100, ["스타벅스", "메가커피", "CU", "GS25", "이디야"], "mixed", ["회사", "데이트"]),
    (17, 9, 1400, 15000, 100, ["티머니", "코레일"], "card", ["회사"]),
    (18, 3, 5000, 30000, 100, ["카카오T"], "card", []),
    (19, 3, 30000, 90000, 1000, ["SK에너지", "GS칼텍스"], "card", []),
    (20, 4, 20000, 150000, 1000, ["무신사", "유니클로", "준오헤어"], "card", []),
    (21, 7, 5000, 60000, 100, ["다이소", "쿠팡", "올리브영"], "card", []),
    (22, 2, 50000, 400000, 1000, ["야놀자", "대한항공", "제주렌트카"], "card", ["여행"]),
    (24, 3, 12000, 40000, 1000, ["CGV", "메가박스", "인터파크티켓"], "card", ["데이트"]),
    (25, 3, 5000, 60000, 100, ["연세내과", "온누리약국", "서울치과"], "card", ["병원"]),
    (7, 1, 50000, 300000, 10000, ["클래스101", "YBM"], "bank", []),
    (8, 2, 50000, 200000, 10000, ["경조사비", "선물하기"], "bank", ["경조사"]),
]


@dataclass
class Entry:
    ledger: int
    day: date
    kind: str
    lines: list[tuple[int, int, int]]  # (account_id, debit, credit)
    created_by: int
    description: str | None = None
    merchant: str | None = None
    recurring_id: int | None = None
    tags: list[str] = field(default_factory=list)


def month_iter(start: date, end: date):
    y, m = start.year, start.month
    while date(y, m, 1) <= end:
        yield date(y, m, 1)
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)


def dom(first: date, day: int) -> date:
    return first.replace(day=min(day, calendar.monthrange(first.year, first.month)[1]))


def sort_lines(lines):
    """앱 규칙(FUNC-17): 지갑(account_id 순) → 수익·비용."""
    return sorted(lines, key=lambda l: (ACC[l[0]][5] is None, l[0]))


def build():
    fixed: list[Entry] = []
    months = list(month_iter(date(2025, 1, 1), END))

    # 기초 잔액 (SC-01)
    for acc, amt in ((CASH, 100_000), (BANK, 3_000_000), (SAVINGS, 5_000_000)):
        fixed.append(Entry(1, date(2025, 1, 1), "OPENING", [(acc, amt, 0), (EQUITY, 0, amt)], 2,
                           description="기초 잔액"))

    for m in months:
        # 현금 인출 (매월 1일)
        fixed.append(Entry(1, m, "TRANSFER", [(BANK, 0, 100_000), (CASH, 100_000, 0)], 2,
                           description="현금 인출", merchant="KB ATM"))
        if dom(m, 31) > END:
            continue
        fixed.append(Entry(1, dom(m, 10), "EXPENSE", [(BANK, 0, 0), (15, 0, 0)], 2,
                           description="아파트 관리비", merchant="관리사무소"))  # 금액은 아래에서
        fixed.append(Entry(1, dom(m, 26), "TRANSFER", [(BANK, 0, 1_500_000), (SAVINGS, 1_500_000, 0)], 2,
                           description="비상금 적금 자동이체"))
        fixed.append(Entry(1, dom(m, 31), "INCOME", [(SAVINGS, 0, 0), (28, 0, 0)], 2,
                           description="적금 이자", merchant="KB국민은행"))  # 금액은 잔액 기준
        if m.month == 9:
            fixed.append(Entry(1, dom(m, 25), "INCOME", [(BANK, 1_500_000, 0), (27, 0, 1_500_000)], 2,
                               description="추석 상여금"))
        # 정기 거래 (recurring_rule 1·2·4, 3은 2025년만)
        for rid, day, kind, wallet, cat, amt, desc, last in (
                (1, 25, "INCOME", BANK, 26, 3_500_000, "지민 월급", None),
                (2, 25, "INCOME", BANK, 26, 3_500_000, "서준 월급", None),
                (3, 5, "EXPENSE", CARD, 23, 13_500, "넷플릭스", date(2025, 12, 1)),
                (4, 15, "EXPENSE", CARD, 16, 89_000, "휴대폰 2회선", None)):
            if last and m > last:
                continue
            lines = [(wallet, amt, 0), (cat, 0, amt)] if kind == "INCOME" else [(wallet, 0, amt), (cat, amt, 0)]
            fixed.append(Entry(1, dom(m, day), kind, lines, 2, description=desc, recurring_id=rid))
        # 카드 대금 (14일, 지난달 사용액) — 금액은 시뮬레이션 중에 결정
        if m > months[0]:
            fixed.append(Entry(1, dom(m, 14), "TRANSFER", [(BANK, 0, 0), (CARD, 0, 0)], 2,
                               description=f"{(m - timedelta(days=1)).month}월 카드대금", merchant="신한카드"))

    n_random = TOTAL_ENTRIES - LEDGER2_ENTRIES - len(fixed)
    days = [date(2025, 1, 1) + timedelta(days=i) for i in range((END - date(2025, 1, 1)).days + 1)]
    weights = [t[1] for t in EXPENSE_TEMPLATES]
    randoms: list[Entry] = []
    for _ in range(n_random):
        d = random.choice(days)
        if random.random() < 0.012:
            amt = random.randrange(10_000, 120_000, 1000)
            randoms.append(Entry(1, d, "INCOME", [(BANK, amt, 0), (10, 0, amt)], random.choice([2, 3]),
                                 merchant="당근마켓", description="중고 거래"))
            continue
        acc, _, lo, hi, unit, merchants, pref, tags = random.choices(EXPENSE_TEMPLATES, weights)[0]
        amt = random.randrange(lo, hi + 1, unit) if unit > 1 else random.randint(lo, hi)
        amt = max(unit, amt // unit * unit)
        wallet = {"card": CARD, "bank": BANK}.get(pref) or (CASH if random.random() < 0.45 and amt <= 20000 else CARD)
        e = Entry(1, d, "EXPENSE", [(wallet, 0, amt), (acc, amt, 0)], random.choice([2, 2, 3]),
                  merchant=random.choice(merchants))
        if tags and random.random() < 0.25:
            e.tags = [random.choice(tags)]
        if d.month in (1, 2, 9, 10) and random.random() < 0.05:
            e.tags.append("명절")
        randoms.append(e)

    ledger1 = sorted(fixed + randoms, key=lambda e: (e.day, e.kind != "OPENING", e.recurring_id is None))

    # --- 잔액·엄격 예산 시뮬레이션 (트리거가 거부할 데이터를 만들지 않음) --------
    bal = {CASH: 0, BANK: 0, CARD: 0, SAVINGS: 0}
    card_charges: dict[tuple[int, int], int] = {}
    strict_spent: dict[tuple[int, int], int] = {}
    out: list[Entry] = []
    for e in ledger1:
        ym = (e.day.year, e.day.month)
        if e.merchant == "관리사무소":
            amt = random.randrange(230_000, 300_000, 10)
            e.lines = [(BANK, 0, amt), (15, amt, 0)]
        elif e.merchant == "KB국민은행":
            amt = max(1, bal[SAVINGS] * 3 // 1200 // 10 * 10)
            e.lines = [(SAVINGS, amt, 0), (28, 0, amt)]
        elif e.merchant == "신한카드":
            prev = (e.day.year - (e.day.month == 1), 12 if e.day.month == 1 else e.day.month - 1)
            amt = card_charges.get(prev, 0)
            if amt == 0:
                continue
            e.lines = [(BANK, 0, amt), (CARD, amt, 0)]
        if e.kind == "EXPENSE" and e.recurring_id is None:
            acc, amt = e.lines[1][0], e.lines[1][1]
            if TOP.get(acc) == STRICT_TOP:
                room = STRICT_LIMIT - strict_spent.get(ym, 0)
                if amt > room:
                    acc = random.choice([12, 13, 21])  # 엄격 예산이 막는 지출은 다른 분류로
                e.lines[1] = (acc, amt, 0)
            wallet = e.lines[0][0]
            if wallet in (CASH, BANK) and bal[wallet] < amt:
                wallet = CARD
            e.lines = [(wallet, 0, amt), (acc, amt, 0)]
        # 반영
        for acc, dr, cr in e.lines:
            if acc in bal:
                bal[acc] += (dr - cr) if ACC[acc][4] == "ASSET" else (cr - dr)
                assert acc == CARD or bal[acc] >= 0, (e, bal)
            if acc == CARD and cr:
                card_charges[ym] = card_charges.get(ym, 0) + cr
            if TOP.get(acc) == STRICT_TOP and e.recurring_id is None:
                strict_spent[ym] = strict_spent.get(ym, 0) + dr
        out.append(e)

    # 카드 대금이 0이라 빠진 만큼 무작위 지출로 채운다 (총 2,680개 유지)
    while len(out) < TOTAL_ENTRIES - LEDGER2_ENTRIES:
        d = random.choice(days)
        amt = random.randrange(3000, 9000, 100)
        out.append(Entry(1, d, "EXPENSE", [(CARD, 0, amt), (14, amt, 0)], 3, merchant="메가커피"))
        card_charges[(d.year, d.month)] = card_charges.get((d.year, d.month), 0) + amt
    out.sort(key=lambda e: (e.day, e.kind != "OPENING", e.recurring_id is None))

    # 가계부 2 (권한 격리 확인용)
    l2 = [Entry(2, date(2025, 3, 1), "OPENING", [(201, 300_000, 0), (203, 0, 300_000)], 5, description="기초 잔액"),
          Entry(2, date(2025, 3, 1), "OPENING", [(202, 2_000_000, 0), (203, 0, 2_000_000)], 5, description="기초 잔액")]
    for i, m in enumerate(month_iter(date(2025, 3, 1), date(2025, 11, 1))):
        l2.append(Entry(2, dom(m, 10), "INCOME", [(202, 1_200_000, 0), (10, 0, 1_200_000)], 5,
                        merchant="편의점 알바", description="아르바이트비"))
        amt = 450_000 + 10_000 * i
        l2.append(Entry(2, dom(m, 12), "EXPENSE", [(202, 0, amt), (15, amt, 0)], 5, description="월세"))
    assert len(l2) == LEDGER2_ENTRIES

    allents = sorted(out + l2, key=lambda e: (e.day, e.ledger, e.kind != "OPENING", e.recurring_id is None))
    assert len(allents) == TOTAL_ENTRIES
    return allents


def q(v):
    if v is None:
        return "NULL"
    if isinstance(v, (int,)):
        return str(v)
    return "'" + str(v).replace("'", "''") + "'"


def main():
    ph = PasswordHasher()
    entries = build()
    w = sys.stdout.write
    w("-- 0003_seed.sql — 시드 데이터 (tools/gen_seed.py로 생성, 직접 고치지 말 것)\n")
    w("-- 실행: psql -U moa_owner -d moa -v ON_ERROR_STOP=1 -f migrations/0003_seed.sql\n")
    w(f"-- 사용자 5 · 가계부 2 · 계정 36 · 전표 {len(entries):,} / 라인 {sum(len(e.lines) for e in entries):,}\n")
    w(f"-- 시드 사용자 비밀번호는 모두 {SEED_PASSWORD} (argon2id)\n\n")
    w("\\set ON_ERROR_STOP on\nSET client_min_messages = warning;\nBEGIN;\n\n")

    users = [(1, "admin@moa.local", "운영자", "ADMIN"), (2, "jimin@example.com", "김지민", "USER"),
             (3, "seojun@example.com", "박서준", "USER"), (4, "haneul@example.com", "김하늘", "USER"),
             (5, "minho@example.com", "이민호", "USER")]
    w("INSERT INTO app_user (user_id, email, password_hash, display_name, system_role, created_at) OVERRIDING SYSTEM VALUE VALUES\n")
    w(",\n".join(f"  ({i}, {q(e)}, {q(ph.hash(SEED_PASSWORD))}, {q(n)}, {q(r)}, '2024-12-30 09:00+09')"
                 for i, e, n, r in users) + ";\n\n")
    w("INSERT INTO ledger (ledger_id, name, created_at) OVERRIDING SYSTEM VALUE VALUES\n"
      "  (1, '지민·서준 우리집 가계부', '2024-12-31 10:00+09'),\n  (2, '민호 자취 가계부', '2025-02-28 10:00+09');\n\n")
    w("INSERT INTO ledger_member (ledger_id, user_id, role, joined_at) VALUES\n"
      "  (1, 2, 'OWNER', '2024-12-31 10:00+09'), (1, 3, 'EDITOR', '2024-12-31 10:05+09'),\n"
      "  (1, 4, 'VIEWER', '2024-12-31 10:06+09'), (2, 5, 'OWNER', '2025-02-28 10:00+09');\n\n")
    w("INSERT INTO account (account_id, ledger_id, parent_id, name, account_type, wallet_type, sort_order) OVERRIDING SYSTEM VALUE VALUES\n")
    w(",\n".join(f"  ({a}, {q(l)}, {q(p)}, {q(n)}, {q(t)}, {q(wt)}, {s})" for a, l, p, n, t, wt, s in SYSTEM_ACCOUNTS + LEDGER_ACCOUNTS) + ";\n\n")
    w("INSERT INTO tag (ledger_id, name) VALUES\n" + ",\n".join(f"  (1, {q(t)})" for t in TAGS) + ";\n\n")

    # 예산: 가계부 1, 2025-01 ~ 2026-11, 월마다 6개 (월 전체 → 대분류 순). 2026-11은 budget_id 133~138
    w("INSERT INTO budget (ledger_id, budget_month, account_id, amount, alert_ratio, is_strict, created_by)\n"
      "SELECT 1, m::date, b.account_id, b.amount, 0.80, b.is_strict, 2\n"
      "FROM generate_series('2025-01-01'::date, '2026-11-01'::date, INTERVAL '1 month') AS m\n"
      "CROSS JOIN (VALUES (1, NULL::bigint, 5500000, false), (2, 1, 1800000, false), (3, 2, 1000000, false),\n"
      "                   (4, 3, 350000, false), (5, 4, 600000, false), (6, 5, 1400000, true))\n"
      "        AS b(ord, account_id, amount, is_strict)\n"
      "ORDER BY m, b.ord;\n\n")

    w("INSERT INTO recurring_rule (recurring_id, ledger_id, entry_kind, wallet_account_id, category_account_id, amount,\n"
      "                            day_of_month, start_month, end_month, next_run_date, description, is_active, created_by)\n"
      "OVERRIDING SYSTEM VALUE VALUES\n"
      "  (1, 1, 'INCOME',  102, 26, 3500000, 25, '2025-01-01', NULL,         '2026-11-25', '지민 월급',    true,  2),\n"
      "  (2, 1, 'INCOME',  102, 26, 3500000, 25, '2025-01-01', NULL,         '2026-11-25', '서준 월급',    true,  2),\n"
      "  (3, 1, 'EXPENSE', 103, 23,   13500,  5, '2025-01-01', '2025-12-01', '2026-01-05', '넷플릭스',     false, 2),\n"
      "  (4, 1, 'EXPENSE', 103, 16,   89000, 15, '2025-01-01', NULL,         '2026-11-15', '휴대폰 2회선', true,  2);\n\n")

    w("-- 전표와 분개 라인 (전표 id 순 = 날짜 순). 라인은 지갑 → 수익·비용 순\n")
    tag_links = []
    for eid, e in enumerate(entries, start=1):
        w(f"INSERT INTO journal_entry (entry_id, ledger_id, entry_date, entry_kind, description, merchant, recurring_id, created_by, created_at) "
          f"OVERRIDING SYSTEM VALUE VALUES ({eid}, {e.ledger}, '{e.day}', '{e.kind}', {q(e.description)}, {q(e.merchant)}, "
          f"{q(e.recurring_id)}, {e.created_by}, '{e.day} 12:00+09');\n")
        vals = ", ".join(f"({eid}, {e.ledger}, {n}, {a}, {dr}, {cr})"
                         for n, (a, dr, cr) in enumerate(sort_lines(e.lines), start=1))
        w(f"INSERT INTO journal_line (entry_id, ledger_id, line_no, account_id, debit, credit) VALUES {vals};\n")
        tag_links += [(eid, t) for t in dict.fromkeys(e.tags)]
    w("\nINSERT INTO entry_tag (entry_id, tag_id)\nSELECT v.entry_id, t.tag_id\nFROM (VALUES\n")
    w(",\n".join(f"  ({eid}, {q(t)})" for eid, t in tag_links))
    w("\n) AS v(entry_id, name)\nJOIN tag t ON t.ledger_id = 1 AND t.name = v.name;\n\n")

    w("-- IDENTITY 다음 값 맞추기\nDO $$\nBEGIN\n")
    for tbl, col in (("app_user", "user_id"), ("ledger", "ledger_id"), ("account", "account_id"),
                     ("journal_entry", "entry_id"), ("recurring_rule", "recurring_id")):
        w(f"    PERFORM setval(pg_get_serial_sequence('{tbl}', '{col}'), (SELECT max({col}) FROM {tbl}));\n")
    w("END\n$$;\n")
    w("\nCOMMIT;\n")


if __name__ == "__main__":
    main()
