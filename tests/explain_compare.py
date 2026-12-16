"""인덱스·RLS 전후 실행 계획 비교 (TEST-24~26, 시나리오 4.4).

앱이 실제로 보내는 SQL(services/journal.py·report.py)을 그대로 EXPLAIN (ANALYZE, BUFFERS) 한다.
서비스 함수에 넘기는 커서를 감싸서, execute 할 때마다 같은 SQL·파라미터로 실행 계획을 먼저 받는다.

    # seed_perf.sql 을 넣은 DB에서 (없으면 시드 2,680건으로 돈다)
    uv run python -m tests.explain_compare            # MOA_OWNER_URL·MOA_APP_URL·MOA_AUDIT_URL 사용
    uv run python -m tests.explain_compare --runs 5 --markdown

비교 1 (TEST-24·25): IDX-01 idx_entry_ledger_date 있음 / 없음 — moa_owner 트랜잭션 안에서 DROP INDEX 후 ROLLBACK.
비교 2 (TEST-26): RLS 없음(moa_audit, BYPASSRLS) / RLS 적용(moa_app, app.user_id = 가계부 소유자).
대상 가계부: --ledger 로 지정, 없으면 이름이 'perf %'인 가계부 중 마지막 것(없으면 가계부 1).
"""

from __future__ import annotations

import argparse
import os
import statistics
from datetime import date

import psycopg
from psycopg.rows import dict_row

from psycopg import RawCursor
from src.services import journal, report

OWNER_URL = os.environ.get("MOA_OWNER_URL", "postgresql://moa_owner:owner-dev@localhost:5432/moa")
APP_URL = os.environ.get("MOA_APP_URL", "postgresql://moa_app:app-dev@localhost:5432/moa")
AUDIT_URL = os.environ.get("MOA_AUDIT_URL", "postgresql://moa_audit:audit-dev@localhost:5432/moa")


class ExplainCursor:
    """execute(sql, params) 마다 EXPLAIN ANALYZE 결과를 plans 에 남기고, 원래 질의도 실행해 돌려준다."""

    def __init__(self, cur: psycopg.Cursor):
        self.cur, self.plans = cur, []

    def execute(self, sql: str, params=None):
        if sql.lstrip().upper().startswith(("WITH", "SELECT")):
            row = self.cur.execute("EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) " + sql, params).fetchone()
            self.plans.append(next(iter(row.values()))[0])
        return self.cur.execute(sql, params)


def nodes(plan: dict):
    yield plan
    for p in plan.get("Plans", []):
        yield from nodes(p)


def summary(plan: dict) -> tuple[float, int, str]:
    top = plan["Plan"]
    buffers = top.get("Shared Hit Blocks", 0) + top.get("Shared Read Blocks", 0)
    entry_scans = sorted({f"{n['Node Type']}" + (f" on {n['Index Name']}" if "Index Name" in n else "")
                          for n in nodes(top)
                          if n.get("Relation Name") == "journal_entry" or n.get("Index Name", "").startswith(
                              ("idx_entry", "uq_entry"))})
    return plan["Execution Time"], buffers, ", ".join(entry_scans)


QUERIES = {
    "QRY-25 전표 목록 첫 페이지 (2026-01~11, 최신순 20개)":
        lambda cur, lid: journal.search_entries(cur, lid, journal.SearchFilter(date(2026, 1, 1), date(2026, 11, 30))),
    "QRY-31 월 비용 대분류 집계 (2026-10)":
        lambda cur, lid: report.get_expense_breakdown(cur, lid, date(2026, 10, 1)),
    "QRY-26 키워드 'GS25' + 23개월":
        lambda cur, lid: journal.search_entries(cur, lid, journal.SearchFilter(date(2025, 1, 1), date(2026, 11, 30),
                                                                                q="GS25")),
}


def measure(conn: psycopg.Connection, lid: int, runs: int, setup: list[str]) -> dict[str, tuple[float, int, str]]:
    out = {}
    for name, fn in QUERIES.items():
        samples = []
        for _ in range(runs + 1):                     # 첫 번째는 캐시 데우기
            with conn.transaction(force_rollback=True):
                with conn.cursor() as raw:
                    for s in setup:
                        raw.execute(s)
                    cur = ExplainCursor(raw)
                    fn(cur, lid)
                    samples.append(summary(cur.plans[0]))   # 목록은 첫 질의(행), 합계 질의는 제외
        samples = samples[1:]
        t = statistics.median(s[0] for s in samples)
        out[name] = (t, samples[-1][1], samples[-1][2])
    return out


def connect(url: str) -> psycopg.Connection:
    return psycopg.connect(url, cursor_factory=RawCursor, row_factory=dict_row, autocommit=True)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", type=int, default=3)
    ap.add_argument("--markdown", action="store_true", help="시나리오 4.4 표 형식으로 출력")
    ap.add_argument("--ledger", type=int, help="대상 가계부 id (기본: 마지막 perf 가계부, 없으면 1)")
    a = ap.parse_args()

    with connect(OWNER_URL) as owner:
        info = owner.execute(
            "SELECT l.ledger_id, m.user_id, (SELECT count(*) FROM journal_entry) AS entries,\n"
            "       (SELECT count(*) FROM journal_line) AS lines, (SELECT count(*) FROM ledger) AS ledgers,\n"
            "       pg_size_pretty(pg_database_size(current_database())) AS size, version() AS v\n"
            "FROM ledger l JOIN ledger_member m ON m.ledger_id = l.ledger_id AND m.role = 'OWNER'\n"
            "WHERE $1::bigint IS NULL OR l.ledger_id = $1\n"
            "ORDER BY (l.name LIKE 'perf %') DESC, CASE WHEN l.name LIKE 'perf %' THEN l.ledger_id END DESC NULLS LAST,\n"
            "         l.ledger_id\nLIMIT 1", [a.ledger]).fetchone()
        lid, uid = info["ledger_id"], info["user_id"]
        print(f"조건: 전표 {info['entries']:,} / 라인 {info['lines']:,} / {info['size']}, 가계부 {info['ledgers']:,}개, "
              f"대상 가계부 {lid}(소유자 user {uid}), {a.runs}회 중앙값\n  {info['v'].split(',')[0]}\n")
        without_idx = measure(owner, lid, a.runs, ["DROP INDEX idx_entry_ledger_date"])
        with_idx = measure(owner, lid, a.runs, [])

    with connect(AUDIT_URL) as audit:
        no_rls = measure(audit, lid, a.runs, [])
    with connect(APP_URL) as app:
        rls = measure(app, lid, a.runs, [f"SELECT set_config('app.user_id', '{uid}', true)"])

    if a.markdown:
        print("| 질의 | IDX-01 없음 | IDX-01 있음 |\n|---|---|---|")
        for q in QUERIES:
            (t0, b0, s0), (t1, b1, s1) = without_idx[q], with_idx[q]
            print(f"| {q} | {s0}, **{t0:.2f}ms**, {b0:,} buffers | {s1}, **{t1:.2f}ms**, {b1:,} buffers |")
        print(f"\n| 같은 질의를 | RLS 없음 (moa_audit) | RLS 적용 (moa_app, user {uid}) |\n|---|---|---|")
        for q in QUERIES:
            print(f"| {q} | {no_rls[q][0]:.2f}ms | {rls[q][0]:.2f}ms |")
        return
    for title, res in (("IDX-01 없음 (owner)", without_idx), ("IDX-01 있음 (owner)", with_idx),
                       ("RLS 없음 (moa_audit)", no_rls), (f"RLS 적용 (moa_app, user {uid})", rls)):
        print(f"[{title}]")
        for q, (t, b, s) in res.items():
            print(f"  {q}: {t:.2f}ms, {b:,} buffers — {s}")


if __name__ == "__main__":
    main()
