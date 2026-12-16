-- seed_perf.sql — 성능 비교용 대량 데이터 (TEST-24~26). 시드(0003) 뒤에 한 번만 실행한다.
-- 실행: psql -U moa_owner -d moa -v ON_ERROR_STOP=1 -f migrations/perf/seed_perf.sql
--   docker: docker compose exec -T db psql -U moa_owner -d moa -v ON_ERROR_STOP=1 -f - < migrations/perf/seed_perf.sql
-- 만드는 것: 사용자 1,248명(perf0001@example.com ~, 비밀번호 moa1234!) · 가계부 1,248개(소유자 1명씩)
--           가계부마다 통장·카드·기초 순자산 + 전표 170개(2025-01-01 ~ 2026-11-30, 지출 90% · 수입 10%)
--           → 시드와 합쳐 전표 약 21.5만 / 라인 약 43만. 트리거(잔액·차대 검사)를 그대로 거치므로 몇 분 걸린다.
-- 결정적: 금액·날짜·가맹점은 entry_id 해시로 정한다. 다시 실행하면 같은 양이 한 번 더 들어간다(지우려면 DB를 새로 만든다).

SET client_min_messages = warning;
BEGIN;

CREATE TEMP TABLE perf_ledger (ledger_id bigint PRIMARY KEY, user_id bigint, bank bigint, card bigint) ON COMMIT DROP;

DO $$
DECLARE
    v_hash text := (SELECT password_hash FROM app_user WHERE email = 'jimin@example.com');
    v_uid bigint; v_lid bigint; v_bank bigint; v_card bigint; v_eq bigint; v_eid bigint;
BEGIN
    FOR i IN 1..1248 LOOP
        INSERT INTO app_user (email, password_hash, display_name)
        VALUES (format('perf%s@example.com', lpad(i::text, 4, '0')), v_hash, format('성능%s', i))
        RETURNING user_id INTO v_uid;
        INSERT INTO ledger (name) VALUES (format('perf %s', lpad(i::text, 4, '0'))) RETURNING ledger_id INTO v_lid;
        INSERT INTO ledger_member (ledger_id, user_id, role) VALUES (v_lid, v_uid, 'OWNER');
        INSERT INTO account (ledger_id, name, account_type, wallet_type, balance, sort_order)
        VALUES (v_lid, '통장', 'ASSET', 'BANK', 0, 1) RETURNING account_id INTO v_bank;
        INSERT INTO account (ledger_id, name, account_type, wallet_type, balance, sort_order)
        VALUES (v_lid, '카드', 'LIABILITY', 'CARD', 0, 2) RETURNING account_id INTO v_card;
        INSERT INTO account (ledger_id, name, account_type, sort_order)
        VALUES (v_lid, '기초 순자산', 'EQUITY', 99) RETURNING account_id INTO v_eq;
        INSERT INTO journal_entry (ledger_id, entry_date, entry_kind, description, created_by)
        VALUES (v_lid, '2025-01-01', 'OPENING', '기초 잔액', v_uid) RETURNING entry_id INTO v_eid;
        INSERT INTO journal_line (entry_id, ledger_id, line_no, account_id, debit, credit)
        VALUES (v_eid, v_lid, 1, v_bank, 100000000, 0), (v_eid, v_lid, 2, v_eq, 0, 100000000);
        INSERT INTO perf_ledger VALUES (v_lid, v_uid, v_bank, v_card);
    END LOOP;
END $$;

-- 전표 170개씩 (한 문장: 헤더 INSERT … RETURNING → 라인 2개씩)
WITH src AS (
    SELECT p.ledger_id, p.user_id, abs(hashint4((p.ledger_id * 1000 + g)::int)) AS h
    FROM perf_ledger p CROSS JOIN generate_series(1, 170) g
), e AS (
    INSERT INTO journal_entry (ledger_id, entry_date, entry_kind, merchant, created_by)
    SELECT ledger_id,
           date '2025-01-01' + (h % 699),
           CASE WHEN h % 10 = 0 THEN 'INCOME' ELSE 'EXPENSE' END,
           (ARRAY['GS25','CU','스타벅스','이마트','쿠팡','배달의민족','김밥천국','메가커피','다이소','올리브영',
                  '티머니','카카오T','GS칼텍스','CGV','넷플릭스','교보문고','약국','동네마트','마켓컬리','본죽'])[1 + (h / 7) % 20],
           user_id
    FROM src
    RETURNING entry_id, ledger_id, entry_kind
), x AS (
    SELECT e.*, p.bank, p.card, abs(hashint4(e.entry_id::int)) AS k FROM e JOIN perf_ledger p USING (ledger_id)
)
INSERT INTO journal_line (entry_id, ledger_id, line_no, account_id, debit, credit)
SELECT entry_id, ledger_id, 1,
       CASE WHEN entry_kind = 'INCOME' THEN bank WHEN k % 3 = 0 THEN bank ELSE card END,
       CASE WHEN entry_kind = 'INCOME' THEN 3000000 ELSE 0 END,
       CASE WHEN entry_kind = 'INCOME' THEN 0 ELSE 1000 + (k % 120) * 500 END
FROM x
UNION ALL
SELECT entry_id, ledger_id, 2,
       CASE WHEN entry_kind = 'INCOME' THEN 26
            ELSE (ARRAY[12,13,14,15,16,17,18,19,20,21,22,23,24,25])[1 + (k / 3) % 14] END,
       CASE WHEN entry_kind = 'INCOME' THEN 0 ELSE 1000 + (k % 120) * 500 END,
       CASE WHEN entry_kind = 'INCOME' THEN 3000000 ELSE 0 END
FROM x;

COMMIT;
ANALYZE;

SELECT (SELECT count(*) FROM journal_entry) AS entries,
       (SELECT count(*) FROM journal_line) AS lines,
       (SELECT count(*) FROM ledger) AS ledgers,
       pg_size_pretty(pg_database_size(current_database())) AS db_size;
