-- violations_ledger.sql — 앱을 거치지 않고 moa_app으로 원장 규칙·권한 위반을 시도한다 (SC-11, TEST-15~20)
-- 실행: psql -U moa_app -d moa -f tests/sql/violations_ledger.sql
-- 기대: 모든 시도가 ERROR 또는 0행. 마지막에 행 수·잔액이 그대로인지 확인한다.
\set ON_ERROR_STOP off
\set VERBOSITY terse

\echo '== 기준값'
BEGIN; SELECT set_config('app.user_id', '2', true);
SELECT count(*) AS entries, (SELECT balance FROM account WHERE account_id = 101) AS cash FROM journal_entry WHERE ledger_id = 1;
COMMIT;

\echo '== 1. app.user_id 없이 조회 → 0행'
SELECT count(*) AS visible_entries FROM journal_entry;

\echo '== 2. 지민(user 2)이 남의 가계부 2 조회 → 0행'
BEGIN; SELECT set_config('app.user_id', '2', true);
SELECT count(*) AS ledger2_entries FROM journal_entry WHERE ledger_id = 2;
COMMIT;

\echo '== 3. balance 직접 수정 → permission denied'
BEGIN; SELECT set_config('app.user_id', '2', true);
UPDATE account SET balance = balance + 100000 WHERE account_id = 101;
ROLLBACK;

\echo '== 4. 원장 UPDATE / DELETE → permission denied'
BEGIN; SELECT set_config('app.user_id', '2', true);
UPDATE journal_line SET debit = 1 WHERE line_id = 1;
ROLLBACK;
BEGIN; SELECT set_config('app.user_id', '2', true);
DELETE FROM journal_entry WHERE entry_id = 1;
ROLLBACK;

\echo '== 5. 비밀번호 해시 조회 / DDL → permission denied'
SELECT password_hash FROM app_user LIMIT 1;
CREATE TABLE x (id int);

\echo '== 6. 하늘(VIEWER)이 지출 기록 → RLS 거부'
BEGIN; SELECT set_config('app.user_id', '4', true);
INSERT INTO journal_entry (ledger_id, entry_date, entry_kind, created_by) VALUES (1, '2026-11-08', 'EXPENSE', 4);
ROLLBACK;

\echo '== 7. 서준(EDITOR)이 작성자를 지민으로 위조 → RLS 거부'
BEGIN; SELECT set_config('app.user_id', '3', true);
INSERT INTO journal_entry (ledger_id, entry_date, entry_kind, created_by) VALUES (1, '2026-11-08', 'EXPENSE', 2);
ROLLBACK;

\echo '== 8. 서준(EDITOR)이 지갑 추가 / 구성원 추가 → RLS 거부'
BEGIN; SELECT set_config('app.user_id', '3', true);
INSERT INTO account (ledger_id, name, account_type, wallet_type) VALUES (1, '몰래 통장', 'ASSET', 'BANK');
ROLLBACK;
BEGIN; SELECT set_config('app.user_id', '3', true);
INSERT INTO ledger_member (ledger_id, user_id, role) VALUES (1, 5, 'EDITOR');
ROLLBACK;

\echo '== 9. 지민(OWNER)이 시스템 계정 추가 → RLS 거부 (ADMIN만)'
BEGIN; SELECT set_config('app.user_id', '2', true);
INSERT INTO account (ledger_id, parent_id, name, account_type) VALUES (NULL, 6, '보험2', 'EXPENSE');
ROLLBACK;

\echo '== 10. 가계부 1 전표에 가계부 2 계정(201) 사용 → 트리거 거부'
BEGIN; SELECT set_config('app.user_id', '2', true);
WITH e AS (INSERT INTO journal_entry (ledger_id, entry_date, entry_kind, created_by)
           VALUES (1, '2026-11-08', 'EXPENSE', 2) RETURNING entry_id)
INSERT INTO journal_line (entry_id, ledger_id, line_no, account_id, debit, credit)
SELECT entry_id, 1, 1, 201, 0, 5000 FROM e;
ROLLBACK;

\echo '== 11. 한 라인에 차변·대변 동시 → ck_line_amount'
BEGIN; SELECT set_config('app.user_id', '2', true);
WITH e AS (INSERT INTO journal_entry (ledger_id, entry_date, entry_kind, created_by)
           VALUES (1, '2026-11-08', 'EXPENSE', 2) RETURNING entry_id)
INSERT INTO journal_line (entry_id, ledger_id, line_no, account_id, debit, credit)
SELECT entry_id, 1, 1, 12, 5000, 5000 FROM e;
ROLLBACK;

\echo '== 12. 지출 전표에 자본 계정 → 트리거 거부'
BEGIN; SELECT set_config('app.user_id', '2', true);
WITH e AS (INSERT INTO journal_entry (ledger_id, entry_date, entry_kind, created_by)
           VALUES (1, '2026-11-08', 'EXPENSE', 2) RETURNING entry_id)
INSERT INTO journal_line (entry_id, ledger_id, line_no, account_id, debit, credit)
SELECT entry_id, 1, 1, 105, 0, 5000 FROM e;
ROLLBACK;

\echo '== 13. 지출 전표에 수익 계정(커밋 시 entry_shape)'
BEGIN; SELECT set_config('app.user_id', '2', true);
WITH e AS (INSERT INTO journal_entry (ledger_id, entry_date, entry_kind, created_by)
           VALUES (1, '2026-11-08', 'EXPENSE', 2) RETURNING entry_id)
INSERT INTO journal_line (entry_id, ledger_id, line_no, account_id, debit, credit)
SELECT entry_id, 1, n, a, d, c FROM e, (VALUES (1, 102, 0, 5000), (2, 10, 5000, 0)) v(n, a, d, c);
COMMIT;

\echo '== 14. 차대 불일치(커밋 시 entry_balanced)'
BEGIN; SELECT set_config('app.user_id', '2', true);
WITH e AS (INSERT INTO journal_entry (ledger_id, entry_date, entry_kind, created_by)
           VALUES (1, '2026-11-08', 'EXPENSE', 2) RETURNING entry_id)
INSERT INTO journal_line (entry_id, ledger_id, line_no, account_id, debit, credit)
SELECT entry_id, 1, n, a, d, c FROM e, (VALUES (1, 103, 0, 8000), (2, 12, 9000, 0)) v(n, a, d, c);
COMMIT;

\echo '== 15. 어긋난 역분개(커밋 시 reversal_mirror) — 원 전표 101의 금액을 1원 다르게'
BEGIN; SELECT set_config('app.user_id', '2', true);
WITH r AS (INSERT INTO journal_entry (ledger_id, entry_date, entry_kind, reverses_entry_id, created_by)
           SELECT ledger_id, entry_date, 'REVERSAL', entry_id, 2 FROM journal_entry WHERE entry_id = 101
           RETURNING entry_id)
INSERT INTO journal_line (entry_id, ledger_id, line_no, account_id, debit, credit)
SELECT r.entry_id, l.ledger_id, l.line_no, l.account_id,
       CASE WHEN l.credit > 0 THEN l.credit + 1 ELSE 0 END,
       CASE WHEN l.debit  > 0 THEN l.debit  + 1 ELSE 0 END
FROM r, journal_line l WHERE l.entry_id = 101;
COMMIT;

\echo '== 16. 3단계 계정 → 트리거 거부'
BEGIN; SELECT set_config('app.user_id', '2', true);
INSERT INTO account (ledger_id, parent_id, name, account_type) VALUES (1, 12, '분식', 'EXPENSE');
ROLLBACK;

\echo '== 17. 태그 이름에 공백 → ck_tag_name'
BEGIN; SELECT set_config('app.user_id', '2', true);
INSERT INTO tag (ledger_id, name) VALUES (1, '이사 준비');
ROLLBACK;

\echo '== 결과: 기준값과 같아야 한다'
BEGIN; SELECT set_config('app.user_id', '2', true);
SELECT count(*) AS entries, (SELECT balance FROM account WHERE account_id = 101) AS cash FROM journal_entry WHERE ledger_id = 1;
COMMIT;
