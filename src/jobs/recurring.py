"""정기 거래 배치 (FUNC-32). cron 매일 00:10:

    10 0 * * * cd /srv/moa && uv run python -m src.jobs.recurring >> logs/recurring.log 2>&1
    docker compose exec app uv run --no-sync python -m src.jobs.recurring --date 2026-11-25

moa_batch 계정(MOA_BATCH_URL)으로 접속한다. 실패한 규칙이 있으면 종료 코드 1.
"""

from __future__ import annotations

import argparse
import logging
import sys
from datetime import date

from .. import db
from ..services.recurring import run_recurring_rules


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m src.jobs.recurring", description="정기 거래 실행")
    p.add_argument("--date", type=date.fromisoformat, default=date.today(), help="기준일 (기본: 오늘)")
    args = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        with db.connect("batch") as conn:
            result = run_recurring_rules(conn, args.date)
    finally:
        db.close_pools()
    print(result.summary())
    for f in result.failures:
        print(f"  실패: 규칙 {f['rule']} {f['error']} {f['message']}")
    return 1 if result.failed else 0


if __name__ == "__main__":
    sys.exit(main())
