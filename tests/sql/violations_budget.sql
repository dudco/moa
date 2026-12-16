-- violations_budget.sql — 예산 규칙·권한 위반 시도 (SC-04, SC-11, TEST-21)
-- 실행: psql -U moa_app -d moa -f tests/sql/violations_budget.sql
\set ON_ERROR_STOP off
\set VERBOSITY terse

\echo '== 1. 서준(EDITOR)이 예산 설정 → RLS 거부'
BEGIN; SELECT set_config('app.user_id', '3', true);
INSERT INTO budget (ledger_id, budget_month, account_id, amount, created_by) VALUES (1, '2026-12-01', 3, 400000, 3);
ROLLBACK;

\echo '== 2. 소분류(외식 12)에 예산 → trg_budget_guard'
BEGIN; SELECT set_config('app.user_id', '2', true);
INSERT INTO budget (ledger_id, budget_month, account_id, amount, created_by) VALUES (1, '2026-12-01', 12, 400000, 2);
ROLLBACK;

\echo '== 3. 수익 계정(급여 9)에 예산 → fk_budget_account'
BEGIN; SELECT set_config('app.user_id', '2', true);
INSERT INTO budget (ledger_id, budget_month, account_id, amount, created_by) VALUES (1, '2026-12-01', 9, 400000, 2);
ROLLBACK;

\echo '== 4. 11월 월 전체 예산 하나 더 → uq_budget_month (NULLS NOT DISTINCT)'
BEGIN; SELECT set_config('app.user_id', '2', true);
INSERT INTO budget (ledger_id, budget_month, account_id, amount, created_by) VALUES (1, '2026-11-01', NULL, 1, 2);
ROLLBACK;

\echo '== 5. 월 1일이 아닌 날짜 / 알림 비율 1.5 → CHECK'
BEGIN; SELECT set_config('app.user_id', '2', true);
INSERT INTO budget (ledger_id, budget_month, account_id, amount, created_by) VALUES (1, '2026-12-15', 1, 1, 2);
ROLLBACK;
BEGIN; SELECT set_config('app.user_id', '2', true);
INSERT INTO budget (ledger_id, budget_month, account_id, amount, alert_ratio, created_by) VALUES (1, '2026-12-01', 1, 1, 1.5, 2);
ROLLBACK;

\echo '== 6. 남의 가계부(2)에 예산 → RLS 거부'
BEGIN; SELECT set_config('app.user_id', '2', true);
INSERT INTO budget (ledger_id, budget_month, account_id, amount, created_by) VALUES (2, '2026-12-01', 1, 1, 2);
ROLLBACK;

\echo '== 7. 예산 복사 두 번 → 두 번째는 0행 (QRY-28)'
BEGIN; SELECT set_config('app.user_id', '2', true);
INSERT INTO budget (ledger_id, budget_month, account_id, amount, alert_ratio, is_strict, created_by)
SELECT b.ledger_id, '2026-12-01', b.account_id, b.amount, b.alert_ratio, b.is_strict, app_uid()
FROM budget b WHERE b.ledger_id = 1 AND b.budget_month = '2026-11-01'
ON CONFLICT ON CONSTRAINT uq_budget_month DO NOTHING;
INSERT INTO budget (ledger_id, budget_month, account_id, amount, alert_ratio, is_strict, created_by)
SELECT b.ledger_id, '2026-12-01', b.account_id, b.amount, b.alert_ratio, b.is_strict, app_uid()
FROM budget b WHERE b.ledger_id = 1 AND b.budget_month = '2026-11-01'
ON CONFLICT ON CONSTRAINT uq_budget_month DO NOTHING;
ROLLBACK;
