#!/usr/bin/env bash
# 서버에 직접 설치한 PostgreSQL(16 이상)에 MOA DB를 처음 만든다. 한 번만 실행.
#
#   set -a; . ./.env.prod; set +a        # 비밀번호·DB 이름 읽기
#   bash tools/init_server_db.sh
#
# 하는 일 (docker/db/10-init.sh 와 같은 순서):
#   1) superuser로 0001_roles.sql  → 계정 moa_owner/app/batch/audit + DB "$MOA_DB_NAME"
#   2) moa_owner로 0002_schema → 0003_seed(MOA_SEED=1일 때, 시연 데이터) → 0004_tuning
#
# 환경변수
#   MOA_DB_NAME   만들 DB 이름 (기본 moa). 이미 있는 DB면 멈춘다 (새 DB여야 한다)
#   MOA_OWNER_PW MOA_APP_PW MOA_BATCH_PW MOA_AUDIT_PW   계정 비밀번호 (필수)
#   MOA_SEED      1이면 시연 데이터(0003_seed.sql)를 넣는다 (기본 1)
#   PG_HOST PG_PORT   moa_owner가 접속할 주소 (기본 localhost 5432)
#   PSQL_SU       superuser psql 명령 (기본 "sudo -u postgres psql")
set -euo pipefail
cd "$(dirname "$0")/.."

DB="${MOA_DB_NAME:-moa}"
HOST="${PG_HOST:-localhost}"
PORT="${PG_PORT:-5432}"
PSQL_SU="${PSQL_SU:-sudo -u postgres psql}"
for v in MOA_OWNER_PW MOA_APP_PW MOA_BATCH_PW MOA_AUDIT_PW; do
    [ -n "${!v:-}" ] || { echo "$v 가 비어 있습니다 (.env.prod 를 읽었는지 확인)"; exit 1; }
done

su_q() { $PSQL_SU -p "$PORT" -d postgres -v ON_ERROR_STOP=1 -tAq "$@"; }

su_q -c "SELECT 1" >/dev/null || { echo "superuser로 접속하지 못했습니다 (PSQL_SU=\"$PSQL_SU\", 포트 $PORT)"; exit 1; }

if [ "$(su_q -c "SELECT 1 FROM pg_database WHERE datname = '$DB'")" = "1" ]; then
    echo "DB \"$DB\" 가 이미 있습니다. 새 DB에만 설치합니다."
    echo "처음부터 다시 하려면: DROP DATABASE \"$DB\"; DROP ROLE moa_app, moa_batch, moa_audit, moa_owner;"
    exit 1
fi
if [ "$(su_q -c "SELECT 1 FROM pg_roles WHERE rolname = 'moa_owner'")" = "1" ]; then
    echo "계정 moa_owner 가 이미 있습니다. 다른 MOA 설치가 있는지 확인하세요 (위 DROP 안내 참고)."
    exit 1
fi

echo "1) 계정 4개와 DB \"$DB\""
$PSQL_SU -p "$PORT" -d postgres -v ON_ERROR_STOP=1 -q \
    -v owner_pw="$MOA_OWNER_PW" -v app_pw="$MOA_APP_PW" \
    -v batch_pw="$MOA_BATCH_PW" -v audit_pw="$MOA_AUDIT_PW" -v dbname="$DB" \
    -f - < migrations/0001_roles.sql

for f in migrations/[0-9][0-9][0-9][0-9]_*.sql; do
    case "$(basename "$f")" in
        0001_*) continue ;;
        *_seed.sql) [ "${MOA_SEED:-1}" = "1" ] || { echo "   건너뜀 $f (MOA_SEED=0)"; continue; } ;;
    esac
    echo "2) $f"
    PGPASSWORD="$MOA_OWNER_PW" psql -h "$HOST" -p "$PORT" -U moa_owner -d "$DB" -v ON_ERROR_STOP=1 -q -f "$f"
done

echo "완료: postgresql://moa_app:…@$HOST:$PORT/$DB"
PGPASSWORD="$MOA_OWNER_PW" psql -h "$HOST" -p "$PORT" -U moa_owner -d "$DB" -tAc \
    "SELECT '사용자 ' || (SELECT count(*) FROM app_user) || '명, 가계부 ' || (SELECT count(*) FROM ledger) || '개, 전표 ' || (SELECT count(*) FROM journal_entry) || '건'"
