#!/usr/bin/env bash
# postgres 이미지가 데이터 볼륨을 처음 만들 때 한 번만 실행한다 (/docker-entrypoint-initdb.d).
# 1) superuser로 0001_roles.sql (계정 4개 + DB moa)
# 2) moa_owner로 나머지 migrations/NNNN_*.sql 을 번호 순서대로 (MOA_SEED=0 이면 *_seed.sql 생략)
set -euo pipefail

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname postgres \
     -v owner_pw="$MOA_OWNER_PW" -v app_pw="$MOA_APP_PW" \
     -v batch_pw="$MOA_BATCH_PW" -v audit_pw="$MOA_AUDIT_PW" \
     -f /migrations/0001_roles.sql

for f in /migrations/[0-9][0-9][0-9][0-9]_*.sql; do
    case "$(basename "$f")" in
        0001_*) continue ;;
        *_seed.sql) [ "${MOA_SEED:-1}" = "1" ] || { echo "skip $f (MOA_SEED=0)"; continue; } ;;
    esac
    echo "apply $f"
    PGPASSWORD="$MOA_OWNER_PW" psql -v ON_ERROR_STOP=1 -q --username moa_owner --dbname moa -f "$f"
done
