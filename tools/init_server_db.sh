#!/usr/bin/env bash
# 서버에 직접 설치한 PostgreSQL(16 이상)에 MOA를 설치한다. 한 번만 실행.
#
#   set -a; . ./.env.prod; set +a        # 비밀번호·DB 이름 읽기 (.env.example 을 복사해 채운 파일)
#   bash tools/init_server_db.sh
#
# 방식 3가지
#   A) MOA_DB_URL 이 있으면: 계정 하나 방식. superuser·CREATEROLE 없이 그 계정(DB 소유자 등)으로
#      스키마 "$MOA_DB_SCHEMA" 를 만들어 설치한다. 앱도 같은 MOA_DB_URL 로 접속한다(src/config.py).
#      RLS는 FORCE로 소유자에게도 적용, 배치·감사는 application_name=moa_rls_bypass 로 우회.
#   아래 B·C는 superuser(PSQL_SU)가 필요하다.
# B) DB "$MOA_DB_NAME" 이 없으면: 새 DB를 만들고 public 스키마에 설치 (docker/db/10-init.sh 와 같다)
# C) DB "$MOA_DB_NAME" 이 이미 있으면: 그 DB 안에 스키마 "$MOA_DB_SCHEMA"(기본 moa)를 만들어 설치.
#   기존 스키마·테이블·DB 설정은 건드리지 않는다. MOA 계정 4개의 search_path만 그 스키마로 둔다.
#
# 환경변수
#   MOA_DB_URL      (A) postgresql://계정:비밀번호@호스트:포트/DB  (비밀번호의 특수문자는 %XX로)
#   MOA_DB_NAME     DB 이름 (기본 moa)
#   MOA_DB_SCHEMA   이미 있는 DB에 설치할 때 쓸 스키마 (기본 moa)
#   MOA_OWNER_PW MOA_APP_PW MOA_BATCH_PW MOA_AUDIT_PW   (B·C) 새로 만들 계정 비밀번호
#   MOA_SEED        1이면 시연 데이터(0003_seed.sql)를 넣는다 (기본 1)
#   PG_HOST PG_PORT moa_owner가 접속할 주소 (기본 localhost 5432)
#   PSQL_SU         superuser psql 명령 (기본 "sudo -u postgres psql")
set -euo pipefail
cd "$(dirname "$0")/.."

DB="${MOA_DB_NAME:-moa}"
SCHEMA="${MOA_DB_SCHEMA:-moa}"
HOST="${PG_HOST:-localhost}"
PORT="${PG_PORT:-5432}"
PSQL_SU="${PSQL_SU:-sudo -u postgres psql}"
[[ "$SCHEMA" =~ ^[a-z_][a-z0-9_]*$ ]] || { echo "MOA_DB_SCHEMA는 영문 소문자·숫자·_ 만: $SCHEMA"; exit 1; }

if [ -n "${MOA_DB_URL:-}" ]; then
    u_psql() { psql "$MOA_DB_URL" -v ON_ERROR_STOP=1 -q "$@"; }
    me="$(u_psql -tAc "SELECT current_user || '@' || current_database()")" || { echo "MOA_DB_URL 로 접속하지 못했습니다"; exit 1; }
    if [ "$(u_psql -tAc "SELECT 1 FROM pg_namespace WHERE nspname = '$SCHEMA'")" = "1" ]; then
        echo "스키마 \"$SCHEMA\" 가 이미 있습니다. 다시 설치하려면: DROP SCHEMA $SCHEMA CASCADE;  (또는 MOA_DB_SCHEMA 로 다른 이름)"
        exit 1
    fi
    echo "계정 하나 방식: $me 에 스키마 \"$SCHEMA\" 를 만들어 설치"
    u_psql -c "CREATE SCHEMA \"$SCHEMA\""
    echo "2) migrations/0002_schema.sql (single_account)"
    PGOPTIONS="-c search_path=$SCHEMA" u_psql -v schema="$SCHEMA" -v single_account=true -f migrations/0002_schema.sql
    if [ "${MOA_SEED:-1}" = "1" ]; then
        echo "2) migrations/0003_seed.sql"
        PGAPPNAME=moa_rls_bypass PGOPTIONS="-c search_path=$SCHEMA" u_psql -f migrations/0003_seed.sql
    fi
    echo "   (0004_tuning 은 앱 접속 옵션 random_page_cost=1.1 로 대신)"
    PGAPPNAME=moa_rls_bypass PGOPTIONS="-c search_path=$SCHEMA" u_psql -tAc \
        "SELECT '완료: 사용자 ' || (SELECT count(*) FROM app_user) || '명, 가계부 ' || (SELECT count(*) FROM ledger) || '개, 전표 ' || (SELECT count(*) FROM journal_entry) || '건'"
    exit 0
fi

for v in MOA_OWNER_PW MOA_APP_PW MOA_BATCH_PW MOA_AUDIT_PW; do
    [ -n "${!v:-}" ] || { echo "$v 가 비어 있습니다 (.env.prod 를 읽었는지 확인)"; exit 1; }
done
[[ "$SCHEMA" =~ ^[a-z_][a-z0-9_]*$ ]] || { echo "MOA_DB_SCHEMA는 영문 소문자·숫자·_ 만: $SCHEMA"; exit 1; }

su_q() { local d="$1"; shift; $PSQL_SU -p "$PORT" -d "$d" -v ON_ERROR_STOP=1 -tAq "$@"; }
owner_psql() { PGPASSWORD="$MOA_OWNER_PW" psql -h "$HOST" -p "$PORT" -U moa_owner -d "$DB" -v ON_ERROR_STOP=1 -q "$@"; }

su_q postgres -c "SELECT 1" >/dev/null || { echo "superuser로 접속하지 못했습니다 (PSQL_SU=\"$PSQL_SU\", 포트 $PORT)"; exit 1; }
if [ "$(su_q postgres -c "SELECT 1 FROM pg_roles WHERE rolname = 'moa_owner'")" = "1" ]; then
    echo "계정 moa_owner 가 이미 있습니다. MOA가 이미 설치됐는지 확인하세요."
    echo "다시 설치하려면 MOA 스키마(또는 DB)를 지운 뒤: DROP ROLE moa_app, moa_batch, moa_audit, moa_owner;"
    exit 1
fi

roles_args=(-v owner_pw="$MOA_OWNER_PW" -v app_pw="$MOA_APP_PW" -v batch_pw="$MOA_BATCH_PW" -v audit_pw="$MOA_AUDIT_PW" -v dbname="$DB")

if [ "$(su_q postgres -c "SELECT 1 FROM pg_database WHERE datname = '$DB'")" = "1" ]; then
    MODE=schema
    if [ "$(su_q "$DB" -c "SELECT 1 FROM pg_namespace WHERE nspname = '$SCHEMA'")" = "1" ]; then
        echo "DB \"$DB\" 에 스키마 \"$SCHEMA\" 가 이미 있습니다. MOA_DB_SCHEMA 로 다른 이름을 정하세요."
        exit 1
    fi
    echo "DB \"$DB\" 가 이미 있음 → 스키마 \"$SCHEMA\" 에 설치 (기존 내용은 그대로)"
    echo "1) 계정 4개"
    $PSQL_SU -p "$PORT" -d postgres -v ON_ERROR_STOP=1 -q "${roles_args[@]}" -v skip_db=1 -f - < migrations/0001_roles.sql
    echo "1) 스키마 \"$SCHEMA\" (소유 moa_owner), 접속 권한, 계정별 search_path·random_page_cost"
    su_q "$DB" <<SQL
CREATE SCHEMA "$SCHEMA" AUTHORIZATION moa_owner;
GRANT CONNECT ON DATABASE "$DB" TO moa_owner, moa_app, moa_batch, moa_audit;
ALTER ROLE moa_owner IN DATABASE "$DB" SET search_path = "$SCHEMA";
ALTER ROLE moa_app   IN DATABASE "$DB" SET search_path = "$SCHEMA";
ALTER ROLE moa_batch IN DATABASE "$DB" SET search_path = "$SCHEMA";
ALTER ROLE moa_audit IN DATABASE "$DB" SET search_path = "$SCHEMA";
-- 0004_tuning.sql 대신: DB 전체가 아니라 MOA 계정에만
ALTER ROLE moa_app   IN DATABASE "$DB" SET random_page_cost = 1.1;
ALTER ROLE moa_batch IN DATABASE "$DB" SET random_page_cost = 1.1;
ALTER ROLE moa_audit IN DATABASE "$DB" SET random_page_cost = 1.1;
SQL
else
    MODE=db
    SCHEMA=public
    echo "1) 계정 4개와 새 DB \"$DB\""
    $PSQL_SU -p "$PORT" -d postgres -v ON_ERROR_STOP=1 -q "${roles_args[@]}" -f - < migrations/0001_roles.sql
fi

for f in migrations/[0-9][0-9][0-9][0-9]_*.sql; do
    case "$(basename "$f")" in
        0001_*) continue ;;
        0004_tuning.sql) [ "$MODE" = db ] || continue ;;   # 스키마 설치는 위에서 계정별로 설정함
        *_seed.sql) [ "${MOA_SEED:-1}" = "1" ] || { echo "   건너뜀 $f (MOA_SEED=0)"; continue; } ;;
    esac
    echo "2) $f"
    owner_psql -v schema="$SCHEMA" -f "$f"
done

echo "완료: postgresql://moa_app:…@$HOST:$PORT/$DB (스키마 $SCHEMA)"
owner_psql -tAc "SELECT '사용자 ' || (SELECT count(*) FROM app_user) || '명, 가계부 ' || (SELECT count(*) FROM ledger) || '개, 전표 ' || (SELECT count(*) FROM journal_entry) || '건'"
