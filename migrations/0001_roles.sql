-- 0001_roles.sql — DB 계정 4개와 데이터베이스(기본 이름 moa) 생성
-- 실행: superuser로 1회
--   psql -d postgres -v ON_ERROR_STOP=1 \
--        -v owner_pw=… -v app_pw=… -v batch_pw=… -v audit_pw=… [-v dbname=…] -f migrations/0001_roles.sql
-- dbname을 주지 않으면 moa. -v skip_db=1 이면 계정만 만든다(이미 있는 DB에 스키마로 설치할 때).
-- 서버 배포는 tools/init_server_db.sh 가 이 파일을 부른다.
-- Docker: docker/db/10-init.sh 가 컨테이너 첫 기동 때 환경변수로 실행한다.

\set ON_ERROR_STOP on
\if :{?dbname}
\else
\set dbname moa
\endif

-- 소유자: 모든 객체를 소유하고 스키마를 바꾼다. 원장 수정은 트리거가 막는다.
CREATE ROLE moa_owner LOGIN PASSWORD :'owner_pw';

-- 웹 앱(FastAPI): RLS 적용, 테이블별 최소 GRANT (0002_schema.sql)
CREATE ROLE moa_app   LOGIN PASSWORD :'app_pw'   NOBYPASSRLS;

-- 정기 거래 실행기: RLS 우회, 전표 INSERT와 recurring_rule 일부 UPDATE만
CREATE ROLE moa_batch LOGIN PASSWORD :'batch_pw' BYPASSRLS;

-- 정합성 점검: RLS 우회, 읽기 전용
CREATE ROLE moa_audit LOGIN PASSWORD :'audit_pw' BYPASSRLS;
ALTER ROLE moa_audit SET default_transaction_read_only = on;

-- 모든 응용 계정의 기본값
ALTER ROLE moa_app   SET lock_timeout = '3s';
ALTER ROLE moa_batch SET lock_timeout = '3s';

\if :{?skip_db}
\else
CREATE DATABASE :"dbname" OWNER moa_owner ENCODING 'UTF8' TEMPLATE template0;

REVOKE ALL ON DATABASE :"dbname" FROM PUBLIC;
GRANT CONNECT, TEMPORARY ON DATABASE :"dbname" TO moa_owner;
GRANT CONNECT ON DATABASE :"dbname" TO moa_app, moa_batch, moa_audit;
\endif
