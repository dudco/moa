#!/usr/bin/env bash
# 테스트 전용 DB moa_test 만들기 (pytest가 쓰는 DB, 개발용 moa와 분리).
# - 볼륨을 처음 만들 때 10-init.sh 다음에 자동 실행된다 (MOA_TEST_DB=0 이면 생략)
# - 이미 볼륨이 있으면 수동 실행: docker compose exec db bash /docker-entrypoint-initdb.d/20-test-db.sh
# 스키마(0002 이후, 시드 제외)만 적용한다. 시드는 pytest 시작 때 tests/conftest.py가 매번 다시 넣는다.
set -euo pipefail

[ "${MOA_TEST_DB:-1}" = "1" ] || { echo "skip moa_test (MOA_TEST_DB=0)"; exit 0; }

su_psql() { psql -v ON_ERROR_STOP=1 -q --username "${POSTGRES_USER:-postgres}" --dbname postgres "$@"; }

if [ "$(su_psql -tAc "SELECT 1 FROM pg_database WHERE datname = 'moa_test'")" = "1" ]; then
    echo "moa_test 이미 있음 — 건너뜀 (다시 만들려면 DROP DATABASE moa_test 후 재실행)"
    exit 0
fi

su_psql <<'SQL'
CREATE DATABASE moa_test OWNER moa_owner ENCODING 'UTF8' TEMPLATE template0;
REVOKE ALL ON DATABASE moa_test FROM PUBLIC;
GRANT CONNECT, TEMPORARY ON DATABASE moa_test TO moa_owner;
GRANT CONNECT ON DATABASE moa_test TO moa_app, moa_batch, moa_audit;
SQL

for f in /migrations/[0-9][0-9][0-9][0-9]_*.sql; do
    case "$(basename "$f")" in
        0001_*|*_seed.sql) continue ;;
    esac
    echo "apply $f (moa_test)"
    PGPASSWORD="$MOA_OWNER_PW" psql -v ON_ERROR_STOP=1 -q --username moa_owner --dbname moa_test -f "$f"
done
