-- 0002_schema.sql — MOA 스키마: 테이블 10 · 보안 함수 5 · 트리거 8 · RLS 정책 25 · GRANT · 인덱스
-- 실행: psql -U moa_owner -d moa -v ON_ERROR_STOP=1 -f migrations/0002_schema.sql
--   [-v schema=…] 기본 public. 다른 스키마면 그 스키마가 있어야 하고 moa 계정들의 search_path가 그 스키마여야 한다
--   (tools/init_server_db.sh 가 준비한다)
-- 정본: docs/moa_erd.pdf (1쪽 컬럼, 2쪽 A~E 표), docs/moa_spec.xlsx (BusinessRule·Query 시트),
--       docs/moa_user-scenario.md 4.2~4.4
--
-- 오류 규칙 (FUNC-37이 SQLSTATE + 제약 이름으로 HTTP 상태를 고른다)
--   23514 + ck_account_balance  잔액 부족          → 409 INSUFFICIENT_BALANCE
--   23514 + strict_budget       엄격 예산 초과     → 409 BUDGET_EXCEEDED
--   23514 + entry_balanced      차대 불일치·라인<2 → 422 UNBALANCED_ENTRY
--   23514 + entry_shape / reversal_mirror          → 422 INVALID_ENTRY
--   23514 + 그 밖의 트리거 검사                    → 422 VALIDATION_ERROR
--   55000 + isolation_guard     지출 기록이 READ COMMITTED가 아님 → 500 ISOLATION_GUARD
--                               (ADR 2026-12-16-03)

\set ON_ERROR_STOP on
\if :{?schema}
\else
\set schema public
\endif
-- 계정 하나 방식(-v single_account=true): DB 계정을 새로 만들 수 없는 서버용 (tools/init_server_db.sh 참고)
--   역할별 GRANT를 건너뛰고, 정책 대상을 PUBLIC으로, RLS를 소유자에게도 강제(FORCE)한다.
--   배치·감사 연결은 application_name=moa_rls_bypass 로 RLS를 우회한다(BYPASSRLS 대신).
\if :{?single_account}
\else
\set single_account false
\endif
\if :single_account
\set app_role PUBLIC
\else
\set app_role moa_app
\endif
SET client_min_messages = warning;
SET search_path = :"schema";

BEGIN;

REVOKE ALL ON SCHEMA :"schema" FROM PUBLIC;
\if :single_account
\else
GRANT USAGE ON SCHEMA :"schema" TO moa_app, moa_batch, moa_audit;
\endif

-- ===========================================================================
-- 1. 테이블
-- ===========================================================================

CREATE TABLE app_user (
    user_id        BIGINT       GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    email          VARCHAR(254) NOT NULL
        CONSTRAINT ck_user_email  CHECK (email ~ '^[^@[:space:]]+@[^@[:space:]]+\.[^@[:space:]]+$'),
    password_hash  TEXT         NOT NULL
        CONSTRAINT ck_user_pwhash CHECK (password_hash LIKE '$argon2id$%'),
    display_name   VARCHAR(30)  NOT NULL
        CONSTRAINT ck_user_name   CHECK (btrim(display_name) <> ''),
    system_role    VARCHAR(5)   NOT NULL DEFAULT 'USER'
        CONSTRAINT ck_user_role   CHECK (system_role IN ('USER', 'ADMIN')),
    created_at     TIMESTAMPTZ  NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX uq_user_email_lower ON app_user (lower(email));

CREATE TABLE ledger (
    ledger_id   BIGINT      GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name        VARCHAR(40) NOT NULL
        CONSTRAINT ck_ledger_name CHECK (btrim(name) <> ''),
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE ledger_member (
    ledger_id  BIGINT      NOT NULL REFERENCES ledger (ledger_id),
    user_id    BIGINT      NOT NULL REFERENCES app_user (user_id),
    role       VARCHAR(6)  NOT NULL
        CONSTRAINT ck_member_role CHECK (role IN ('OWNER', 'EDITOR', 'VIEWER')),
    joined_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (ledger_id, user_id)
);
CREATE UNIQUE INDEX uq_member_single_owner ON ledger_member (ledger_id) WHERE role = 'OWNER';
CREATE INDEX idx_member_user ON ledger_member (user_id, ledger_id);                 -- IDX-05

CREATE TABLE account (
    account_id    BIGINT      GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    ledger_id     BIGINT      REFERENCES ledger (ledger_id),        -- NULL = 시스템 계정
    parent_id     BIGINT,
    name          VARCHAR(30) NOT NULL
        CONSTRAINT ck_account_name CHECK (btrim(name) <> ''),
    account_type  VARCHAR(9)  NOT NULL
        CONSTRAINT ck_account_type CHECK (account_type IN ('ASSET', 'LIABILITY', 'EQUITY', 'REVENUE', 'EXPENSE')),
    wallet_type   VARCHAR(7),
    normal_side   CHAR(1) GENERATED ALWAYS AS
                  (CASE WHEN account_type IN ('ASSET', 'EXPENSE') THEN 'D' ELSE 'C' END) STORED,
    balance       BIGINT,                                           -- 반정규화: 지갑 원장 합계(트리거만 갱신)
    sort_order    SMALLINT    NOT NULL DEFAULT 1,
    is_active     BOOLEAN     NOT NULL DEFAULT true,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT ck_account_wallet CHECK (
           (account_type = 'ASSET'     AND wallet_type IN ('CASH', 'BANK', 'SAVINGS'))
        OR (account_type = 'LIABILITY' AND wallet_type = 'CARD')
        OR (account_type IN ('EQUITY', 'REVENUE', 'EXPENSE') AND wallet_type IS NULL)),
    CONSTRAINT ck_account_balance_col CHECK ((wallet_type IS NULL) = (balance IS NULL)),
    CONSTRAINT ck_account_balance     CHECK (balance >= 0 OR wallet_type = 'CARD'),
    CONSTRAINT ck_account_flat        CHECK (parent_id IS NULL OR account_type IN ('REVENUE', 'EXPENSE')),
    CONSTRAINT ck_account_scope       CHECK (account_type IN ('REVENUE', 'EXPENSE') OR ledger_id IS NOT NULL),
    CONSTRAINT ck_account_self        CHECK (parent_id <> account_id),
    CONSTRAINT uq_account_idtype      UNIQUE (account_id, account_type),
    CONSTRAINT uq_account_name        UNIQUE NULLS NOT DISTINCT (ledger_id, parent_id, name),
    CONSTRAINT fk_account_parent      FOREIGN KEY (parent_id, account_type)
                                      REFERENCES account (account_id, account_type)
);
CREATE UNIQUE INDEX uq_account_one_equity ON account (ledger_id) WHERE account_type = 'EQUITY';
CREATE INDEX idx_account_ledger ON account (ledger_id, parent_id);                  -- IDX-07

CREATE TABLE recurring_rule (
    recurring_id         BIGINT       GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    ledger_id            BIGINT       NOT NULL REFERENCES ledger (ledger_id),
    entry_kind           VARCHAR(8)   NOT NULL
        CONSTRAINT ck_rr_kind CHECK (entry_kind IN ('INCOME', 'EXPENSE')),
    wallet_account_id    BIGINT       NOT NULL REFERENCES account (account_id),
    category_account_id  BIGINT       NOT NULL REFERENCES account (account_id),
    amount               BIGINT       NOT NULL
        CONSTRAINT ck_rr_amount CHECK (amount > 0),
    day_of_month         SMALLINT     NOT NULL
        CONSTRAINT ck_rr_day CHECK (day_of_month BETWEEN 1 AND 31),
    start_month          DATE         NOT NULL,
    end_month            DATE,
    next_run_date        DATE         NOT NULL,
    description          VARCHAR(200),
    is_active            BOOLEAN      NOT NULL DEFAULT true,
    created_by           BIGINT       NOT NULL REFERENCES app_user (user_id),
    CONSTRAINT ck_rr_month  CHECK (EXTRACT(DAY FROM start_month) = 1
                                   AND (end_month IS NULL OR EXTRACT(DAY FROM end_month) = 1)),
    CONSTRAINT ck_rr_period CHECK (end_month IS NULL OR end_month >= start_month)
);
CREATE INDEX idx_rr_due ON recurring_rule (next_run_date) WHERE is_active;          -- IDX-06

CREATE TABLE journal_entry (
    entry_id           BIGINT       GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    ledger_id          BIGINT       NOT NULL REFERENCES ledger (ledger_id),
    entry_date         DATE         NOT NULL,
    entry_kind         VARCHAR(8)   NOT NULL
        CONSTRAINT ck_entry_kind CHECK (entry_kind IN ('INCOME', 'EXPENSE', 'TRANSFER', 'OPENING', 'REVERSAL')),
    description        VARCHAR(200),
    merchant           VARCHAR(50),
    reverses_entry_id  BIGINT,
    amends_entry_id    BIGINT,
    recurring_id       BIGINT       REFERENCES recurring_rule (recurring_id),
    request_id         UUID,
    created_by         BIGINT       NOT NULL REFERENCES app_user (user_id),
    created_at         TIMESTAMPTZ  NOT NULL DEFAULT now(),
    CONSTRAINT ck_entry_reversal  CHECK ((entry_kind = 'REVERSAL') = (reverses_entry_id IS NOT NULL)),
    CONSTRAINT ck_entry_amends    CHECK (amends_entry_id IS NULL OR entry_kind IN ('INCOME', 'EXPENSE', 'TRANSFER')),
    CONSTRAINT ck_entry_recurring CHECK (recurring_id IS NULL OR entry_kind IN ('INCOME', 'EXPENSE')),
    CONSTRAINT uq_entry_ledger    UNIQUE (entry_id, ledger_id),
    CONSTRAINT uq_entry_reverses  UNIQUE (reverses_entry_id),
    CONSTRAINT uq_entry_amends    UNIQUE (amends_entry_id),
    CONSTRAINT uq_entry_request   UNIQUE (request_id),
    CONSTRAINT uq_entry_recurring UNIQUE (recurring_id, entry_date),
    CONSTRAINT fk_entry_reverses  FOREIGN KEY (reverses_entry_id, ledger_id)
                                  REFERENCES journal_entry (entry_id, ledger_id),
    CONSTRAINT fk_entry_amends    FOREIGN KEY (amends_entry_id, ledger_id)
                                  REFERENCES journal_entry (entry_id, ledger_id)
);
CREATE INDEX idx_entry_ledger_date ON journal_entry (ledger_id, entry_date DESC, entry_id DESC);  -- IDX-01

CREATE TABLE journal_line (
    line_id     BIGINT   GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    entry_id    BIGINT   NOT NULL,
    ledger_id   BIGINT   NOT NULL,              -- 반정규화(RLS용), fk_line_entry로 전표와 일치 보장
    line_no     SMALLINT NOT NULL
        CONSTRAINT ck_line_no CHECK (line_no >= 1),
    account_id  BIGINT   NOT NULL REFERENCES account (account_id),
    debit       BIGINT   NOT NULL DEFAULT 0,
    credit      BIGINT   NOT NULL DEFAULT 0,
    CONSTRAINT ck_line_amount CHECK (debit >= 0 AND credit >= 0
                                     AND debit <= 1000000000000 AND credit <= 1000000000000
                                     AND (debit = 0) <> (credit = 0)),
    CONSTRAINT uq_line_no      UNIQUE (entry_id, line_no),
    CONSTRAINT uq_line_account UNIQUE (entry_id, account_id),
    CONSTRAINT fk_line_entry   FOREIGN KEY (entry_id, ledger_id)
                               REFERENCES journal_entry (entry_id, ledger_id)
);
CREATE INDEX idx_line_account ON journal_line (account_id, entry_id);              -- IDX-02
-- IDX-03(journal_line (ledger_id, account_id))은 검토 후 만들지 않음 (시나리오 4.4)

CREATE TABLE tag (
    tag_id     BIGINT      GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    ledger_id  BIGINT      NOT NULL REFERENCES ledger (ledger_id),
    name       VARCHAR(20) NOT NULL
        CONSTRAINT ck_tag_name CHECK (name ~ '^[^[:space:]#,]+$'),
    CONSTRAINT uq_tag_name UNIQUE (ledger_id, name)
);

CREATE TABLE entry_tag (
    entry_id  BIGINT NOT NULL REFERENCES journal_entry (entry_id),
    tag_id    BIGINT NOT NULL REFERENCES tag (tag_id),
    PRIMARY KEY (entry_id, tag_id)
);
CREATE INDEX idx_entry_tag_tag ON entry_tag (tag_id, entry_id);                     -- IDX-04

CREATE TABLE budget (
    budget_id     BIGINT        GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    ledger_id     BIGINT        NOT NULL REFERENCES ledger (ledger_id),
    budget_month  DATE          NOT NULL
        CONSTRAINT ck_budget_month CHECK (EXTRACT(DAY FROM budget_month) = 1),
    account_id    BIGINT,                                    -- NULL = 월 전체 예산
    account_type  VARCHAR(9)    NOT NULL DEFAULT 'EXPENSE'  -- 상수 (복합 FK용)
        CONSTRAINT ck_budget_type CHECK (account_type = 'EXPENSE'),
    amount        BIGINT        NOT NULL
        CONSTRAINT ck_budget_amount CHECK (amount >= 0),
    alert_ratio   NUMERIC(3,2)  NOT NULL DEFAULT 0.80
        CONSTRAINT ck_budget_alert CHECK (alert_ratio > 0 AND alert_ratio <= 1),
    is_strict     BOOLEAN       NOT NULL DEFAULT false,
    created_by    BIGINT        NOT NULL REFERENCES app_user (user_id),
    updated_at    TIMESTAMPTZ   NOT NULL DEFAULT now(),
    CONSTRAINT uq_budget_month   UNIQUE NULLS NOT DISTINCT (ledger_id, budget_month, account_id),
    CONSTRAINT fk_budget_account FOREIGN KEY (account_id, account_type)
                                 REFERENCES account (account_id, account_type)
);

-- ===========================================================================
-- 2. 보안 함수 5개
-- ===========================================================================

-- 현재 트랜잭션의 세션 사용자 (QRY-03에서 set_config). 없으면 NULL → RLS가 0행
CREATE FUNCTION app_uid() RETURNS bigint
LANGUAGE sql STABLE PARALLEL SAFE
AS $$ SELECT NULLIF(current_setting('app.user_id', true), '')::bigint $$;

-- 세션 사용자가 p_min_role 이상인 가계부 id. RLS 정책이 매 질의 사용 (IDX-05)
-- SECURITY DEFINER: ledger_member 정책이 자기 자신을 다시 조회하는 재귀를 피한다
CREATE FUNCTION my_ledger_ids(p_min_role text DEFAULT 'VIEWER') RETURNS SETOF bigint
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = :"schema"
AS $$
    SELECT m.ledger_id
    FROM ledger_member m
    WHERE m.user_id = app_uid()
      AND CASE p_min_role
              WHEN 'VIEWER' THEN true
              WHEN 'EDITOR' THEN m.role IN ('EDITOR', 'OWNER')
              WHEN 'OWNER'  THEN m.role = 'OWNER'
              ELSE false
          END
$$;

CREATE FUNCTION is_admin() RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = :"schema"
AS $$
    SELECT EXISTS (SELECT 1 FROM app_user WHERE user_id = app_uid() AND system_role = 'ADMIN')
$$;

-- 로그인용 해시 조회 (QRY-02). moa_app은 password_hash 컬럼을 직접 읽을 수 없다
CREATE FUNCTION auth_password_hash(p_email text)
RETURNS TABLE (user_id bigint, password_hash text, display_name varchar, system_role varchar)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = :"schema"
AS $$
    SELECT u.user_id, u.password_hash, u.display_name, u.system_role
    FROM app_user u
    WHERE lower(u.email) = lower(p_email)
$$;

-- 가계부 + OWNER 구성원 + 자본 계정 '기초 순자산'을 한 번에 (QRY-05)
CREATE FUNCTION create_ledger(p_name text) RETURNS bigint
LANGUAGE plpgsql VOLATILE SECURITY DEFINER SET search_path = :"schema"
AS $$
DECLARE
    v_uid       bigint := app_uid();
    v_ledger_id bigint;
BEGIN
    IF v_uid IS NULL THEN
        RAISE EXCEPTION '로그인이 필요합니다' USING ERRCODE = 'insufficient_privilege';
    END IF;
    INSERT INTO ledger (name) VALUES (p_name) RETURNING ledger_id INTO v_ledger_id;
    INSERT INTO ledger_member (ledger_id, user_id, role) VALUES (v_ledger_id, v_uid, 'OWNER');
    INSERT INTO account (ledger_id, name, account_type, sort_order)
    VALUES (v_ledger_id, '기초 순자산', 'EQUITY', 99);
    RETURN v_ledger_id;
END
$$;

-- ===========================================================================
-- 3. 트리거 함수와 트리거 8개
-- ===========================================================================

-- trg_account_guard: 2단계 제한, 다른 가계부 상위 금지, INSERT 시 balance 0/NULL 강제, 핵심 컬럼 불변
CREATE FUNCTION fn_account_guard() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = :"schema"
AS $$
DECLARE
    v_parent account%ROWTYPE;
BEGIN
    IF TG_OP = 'INSERT' THEN
        NEW.balance := CASE WHEN NEW.wallet_type IS NOT NULL THEN 0 END;
    ELSIF NEW.ledger_id    IS DISTINCT FROM OLD.ledger_id
       OR NEW.parent_id    IS DISTINCT FROM OLD.parent_id
       OR NEW.account_type IS DISTINCT FROM OLD.account_type
       OR NEW.wallet_type  IS DISTINCT FROM OLD.wallet_type THEN
        RAISE EXCEPTION '계정의 가계부·상위 계정·유형·지갑 종류는 바꿀 수 없습니다 (%)', OLD.account_id
            USING ERRCODE = 'check_violation', CONSTRAINT = 'account_immutable';
    END IF;

    IF NEW.parent_id IS NOT NULL AND TG_OP = 'INSERT' THEN
        SELECT * INTO v_parent FROM account WHERE account_id = NEW.parent_id;
        IF FOUND THEN
            IF v_parent.parent_id IS NOT NULL THEN
                RAISE EXCEPTION '계정과목은 2단계까지만 만들 수 있습니다 (상위 계정: %)', v_parent.name
                    USING ERRCODE = 'check_violation', CONSTRAINT = 'account_depth';
            END IF;
            IF v_parent.ledger_id IS NOT NULL AND v_parent.ledger_id IS DISTINCT FROM NEW.ledger_id THEN
                RAISE EXCEPTION '상위 계정(%)은 같은 가계부의 계정이거나 시스템 계정이어야 합니다', NEW.parent_id
                    USING ERRCODE = 'check_violation', CONSTRAINT = 'account_scope';
            END IF;
        END IF;  -- 없으면 fk_account_parent가 거부
    END IF;
    RETURN NEW;
END
$$;

CREATE TRIGGER trg_account_guard
BEFORE INSERT OR UPDATE ON account
FOR EACH ROW EXECUTE FUNCTION fn_account_guard();

-- trg_budget_guard: 예산은 비용 대분류(상위 없음)이면서 같은 가계부 또는 시스템 계정에만
CREATE FUNCTION fn_budget_guard() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = :"schema"
AS $$
DECLARE
    v_acc account%ROWTYPE;
BEGIN
    IF NEW.account_id IS NOT NULL THEN
        SELECT * INTO v_acc FROM account WHERE account_id = NEW.account_id;
        IF FOUND THEN
            IF v_acc.parent_id IS NOT NULL THEN
                RAISE EXCEPTION '예산은 비용 대분류에만 설정할 수 있습니다 (소분류: %)', v_acc.name
                    USING ERRCODE = 'check_violation', CONSTRAINT = 'budget_top_level';
            END IF;
            IF v_acc.ledger_id IS NOT NULL AND v_acc.ledger_id <> NEW.ledger_id THEN
                RAISE EXCEPTION '다른 가계부의 계정(%)에는 예산을 설정할 수 없습니다', NEW.account_id
                    USING ERRCODE = 'check_violation', CONSTRAINT = 'budget_scope';
            END IF;
        END IF;  -- 없거나 비용 계정이 아니면 fk_budget_account가 거부
    END IF;
    RETURN NEW;
END
$$;

CREATE TRIGGER trg_budget_guard
BEFORE INSERT OR UPDATE ON budget
FOR EACH ROW EXECUTE FUNCTION fn_budget_guard();

-- append-only: 전표·라인 UPDATE/DELETE 금지 (소유자 계정 포함)
CREATE FUNCTION fn_ledger_append_only() RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    RAISE EXCEPTION '원장(%)은 수정·삭제할 수 없습니다. 역분개 전표로 정정하세요', TG_TABLE_NAME
        USING ERRCODE = 'restrict_violation', CONSTRAINT = 'ledger_append_only';
END
$$;

CREATE TRIGGER trg_entry_append_only
BEFORE UPDATE OR DELETE ON journal_entry
FOR EACH ROW EXECUTE FUNCTION fn_ledger_append_only();

CREATE TRIGGER trg_line_append_only
BEFORE UPDATE OR DELETE ON journal_line
FOR EACH ROW EXECUTE FUNCTION fn_ledger_append_only();

-- 전표 하나의 원장 규칙 검사 (커밋 시 지연 트리거에서 호출)
--   BR-01 라인 ≥ 2, 차변 합 = 대변 합 / BR-05 유형별 분개 형식 / BR-06 역분개 대칭, 수정 전표 짝
CREATE FUNCTION fn_entry_check(p_entry_id bigint) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = :"schema"
AS $$
DECLARE
    e        journal_entry%ROWTYPE;
    v_orig   journal_entry%ROWTYPE;
    n        int;  dr bigint;  cr bigint;
    n_wallet int;  n_exp int;  n_rev int;  n_eq int;
    ok_dir   boolean;
    v_shape_ok boolean;
    v_diff   int;
BEGIN
    SELECT * INTO e FROM journal_entry WHERE entry_id = p_entry_id;
    IF NOT FOUND THEN
        RETURN;
    END IF;

    SELECT count(*), COALESCE(sum(l.debit), 0), COALESCE(sum(l.credit), 0),
           count(*) FILTER (WHERE a.wallet_type IS NOT NULL),
           count(*) FILTER (WHERE a.account_type = 'EXPENSE'),
           count(*) FILTER (WHERE a.account_type = 'REVENUE'),
           count(*) FILTER (WHERE a.account_type = 'EQUITY'),
           COALESCE(bool_and(CASE
               WHEN e.entry_kind = 'EXPENSE' AND a.account_type = 'EXPENSE' THEN l.debit  > 0
               WHEN e.entry_kind = 'EXPENSE' AND a.wallet_type IS NOT NULL  THEN l.credit > 0
               WHEN e.entry_kind = 'INCOME'  AND a.account_type = 'REVENUE' THEN l.credit > 0
               WHEN e.entry_kind = 'INCOME'  AND a.wallet_type IS NOT NULL  THEN l.debit  > 0
               ELSE true END), true)
      INTO n, dr, cr, n_wallet, n_exp, n_rev, n_eq, ok_dir
    FROM journal_line l
    JOIN account a ON a.account_id = l.account_id
    WHERE l.entry_id = p_entry_id;

    IF n < 2 THEN
        RAISE EXCEPTION '전표 %의 분개 라인이 2개 미만입니다 (%개)', p_entry_id, n
            USING ERRCODE = 'check_violation', CONSTRAINT = 'entry_balanced';
    END IF;
    IF dr <> cr THEN
        RAISE EXCEPTION '전표 %의 차변 합계(%)와 대변 합계(%)가 다릅니다', p_entry_id, dr, cr
            USING ERRCODE = 'check_violation', CONSTRAINT = 'entry_balanced';
    END IF;

    IF e.entry_kind = 'REVERSAL' THEN
        SELECT * INTO v_orig FROM journal_entry WHERE entry_id = e.reverses_entry_id;
        -- 원 전표 라인의 차변·대변을 맞바꾼 집합과 정확히 같아야 한다 (대칭 차집합이 비어야 함)
        SELECT count(*) INTO v_diff FROM (
            (SELECT account_id, credit AS debit, debit AS credit FROM journal_line WHERE entry_id = v_orig.entry_id
             EXCEPT ALL
             SELECT account_id, debit, credit FROM journal_line WHERE entry_id = p_entry_id)
            UNION ALL
            (SELECT account_id, debit, credit FROM journal_line WHERE entry_id = p_entry_id
             EXCEPT ALL
             SELECT account_id, credit, debit FROM journal_line WHERE entry_id = v_orig.entry_id)
        ) d;
        IF v_orig.entry_kind = 'REVERSAL' OR v_diff > 0 OR e.entry_date <> v_orig.entry_date THEN
            RAISE EXCEPTION '역분개 전표 %는 원 전표 %의 차변·대변을 정확히 뒤집어야 합니다', p_entry_id, v_orig.entry_id
                USING ERRCODE = 'check_violation', CONSTRAINT = 'reversal_mirror';
        END IF;
        RETURN;
    END IF;

    v_shape_ok := CASE e.entry_kind
        WHEN 'EXPENSE'  THEN n_exp >= 1 AND n_wallet >= 1 AND n_exp + n_wallet = n AND ok_dir
        WHEN 'INCOME'   THEN n_rev >= 1 AND n_wallet >= 1 AND n_rev + n_wallet = n AND ok_dir
        WHEN 'TRANSFER' THEN n_wallet = n
        WHEN 'OPENING'  THEN n_eq = 1 AND n_wallet >= 1 AND n_eq + n_wallet = n
        ELSE false
    END;
    IF NOT v_shape_ok THEN
        RAISE EXCEPTION '전표 %의 분개가 유형(%)에 맞지 않습니다', p_entry_id, e.entry_kind
            USING ERRCODE = 'check_violation', CONSTRAINT = 'entry_shape';
    END IF;

    -- 수정 전표는 원 전표의 역분개와 짝이어야 한다
    IF e.amends_entry_id IS NOT NULL
       AND NOT EXISTS (SELECT 1 FROM journal_entry r WHERE r.reverses_entry_id = e.amends_entry_id) THEN
        RAISE EXCEPTION '수정 전표 %에는 원 전표 %의 역분개가 함께 있어야 합니다', p_entry_id, e.amends_entry_id
            USING ERRCODE = 'check_violation', CONSTRAINT = 'reversal_mirror';
    END IF;
END
$$;

CREATE FUNCTION fn_entry_check_trg() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = :"schema"
AS $$
BEGIN
    PERFORM fn_entry_check(NEW.entry_id);
    RETURN NULL;
END
$$;

-- 커밋 시점 검사 (지연 제약 트리거)
CREATE CONSTRAINT TRIGGER trg_entry_balanced
AFTER INSERT ON journal_entry
DEFERRABLE INITIALLY DEFERRED
FOR EACH ROW EXECUTE FUNCTION fn_entry_check_trg();

-- 라인이 추가된 전표도 다시 검사 (이미 커밋된 전표에 라인을 덧붙이는 것 방지)
CREATE CONSTRAINT TRIGGER trg_line_balanced
AFTER INSERT ON journal_line
DEFERRABLE INITIALLY DEFERRED
FOR EACH ROW EXECUTE FUNCTION fn_entry_check_trg();

-- trg_line_validate: 분개 계정이 같은 가계부(또는 시스템)·활성인지, 자본 계정은 OPENING(과 그 취소)에서만
CREATE FUNCTION fn_line_validate() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = :"schema"
AS $$
DECLARE
    v_acc   account%ROWTYPE;
    v_kind  varchar;
    v_orig  varchar;
BEGIN
    SELECT * INTO v_acc FROM account WHERE account_id = NEW.account_id;
    IF NOT FOUND THEN
        RETURN NEW;  -- FK가 거부
    END IF;
    SELECT e.entry_kind, o.entry_kind INTO v_kind, v_orig
    FROM journal_entry e
    LEFT JOIN journal_entry o ON o.entry_id = e.reverses_entry_id
    WHERE e.entry_id = NEW.entry_id;

    IF v_acc.ledger_id IS NOT NULL AND v_acc.ledger_id <> NEW.ledger_id THEN
        RAISE EXCEPTION '다른 가계부의 계정(%)으로 분개할 수 없습니다', NEW.account_id
            USING ERRCODE = 'check_violation', CONSTRAINT = 'line_account_scope';
    END IF;
    IF NOT v_acc.is_active AND v_kind IS DISTINCT FROM 'REVERSAL' THEN
        RAISE EXCEPTION '비활성 계정(%)으로는 새로 분개할 수 없습니다', v_acc.name
            USING ERRCODE = 'check_violation', CONSTRAINT = 'line_account_active';
    END IF;
    IF v_acc.account_type = 'EQUITY'
       AND NOT (v_kind = 'OPENING' OR (v_kind = 'REVERSAL' AND v_orig = 'OPENING')) THEN
        RAISE EXCEPTION '자본 계정은 기초 잔액 전표에서만 쓸 수 있습니다'
            USING ERRCODE = 'check_violation', CONSTRAINT = 'line_equity';
    END IF;
    RETURN NEW;
END
$$;

CREATE TRIGGER trg_line_validate
BEFORE INSERT ON journal_line
FOR EACH ROW EXECUTE FUNCTION fn_line_validate();

-- trg_line_post: 지갑 잔액 조건부 UPDATE + 엄격 예산 검사 + 격리 수준 가드
--   잠금 순서: 라인이 '지갑(account_id 순) → 수익·비용' 순으로 들어오므로 지갑 행 → 예산 행(budget_id 순)
CREATE FUNCTION fn_line_post() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = :"schema"
AS $$
DECLARE
    v_acc     account%ROWTYPE;
    v_entry   journal_entry%ROWTYPE;
    v_delta   bigint;
    v_balance bigint;
    v_month   date;
    v_top     bigint;
    b         record;
    v_spent   bigint;
BEGIN
    SELECT * INTO v_acc FROM account WHERE account_id = NEW.account_id;

    -- 1) 지갑 잔액: 읽기·비교·쓰기를 한 문장에서 (BR-03, BR-04, SC-07)
    IF v_acc.wallet_type IS NOT NULL THEN
        v_delta := CASE v_acc.normal_side WHEN 'D' THEN NEW.debit - NEW.credit
                                          ELSE NEW.credit - NEW.debit END;
        UPDATE account
           SET balance = balance + v_delta
         WHERE account_id = NEW.account_id
           AND (wallet_type = 'CARD' OR balance + v_delta >= 0);
        IF NOT FOUND THEN
            SELECT balance INTO v_balance FROM account WHERE account_id = NEW.account_id;
            RAISE EXCEPTION '% 잔액이 부족합니다 (현재 %원, 필요 %원)', v_acc.name, v_balance, -v_delta
                USING ERRCODE = 'check_violation', CONSTRAINT = 'ck_account_balance';
        END IF;
        RETURN NULL;
    END IF;

    -- 2) 비용 증가 라인: 엄격 예산 (BR-09, SC-08). 정기 지출·역분개는 제외
    IF v_acc.account_type = 'EXPENSE' AND NEW.debit > 0 THEN
        SELECT * INTO v_entry FROM journal_entry WHERE entry_id = NEW.entry_id;
        IF v_entry.entry_kind = 'REVERSAL' OR v_entry.recurring_id IS NOT NULL THEN
            RETURN NULL;
        END IF;

        IF current_setting('transaction_isolation') <> 'read committed' THEN
            RAISE EXCEPTION '지출 기록은 READ COMMITTED 격리 수준에서만 할 수 있습니다 (현재 %)',
                            current_setting('transaction_isolation')
                USING ERRCODE = 'object_not_in_prerequisite_state', CONSTRAINT = 'isolation_guard';
        END IF;

        v_month := date_trunc('month', v_entry.entry_date)::date;
        v_top   := COALESCE(v_acc.parent_id, v_acc.account_id);

        FOR b IN
            SELECT bu.budget_id, bu.account_id, bu.amount, COALESCE(a.name, '월 전체') AS name
            FROM budget bu
            LEFT JOIN account a ON a.account_id = bu.account_id
            WHERE bu.ledger_id = NEW.ledger_id
              AND bu.budget_month = v_month
              AND bu.is_strict
              AND (bu.account_id = v_top OR bu.account_id IS NULL)
            ORDER BY bu.budget_id
            FOR UPDATE OF bu
        LOOP
            -- 잠금을 얻은 뒤의 새 문장 = READ COMMITTED의 새 스냅샷 → 먼저 커밋된 지출이 보인다
            SELECT COALESCE(sum(l.debit - l.credit), 0) INTO v_spent
            FROM journal_entry e
            JOIN journal_line l ON l.entry_id = e.entry_id
            JOIN account a      ON a.account_id = l.account_id
            WHERE e.ledger_id = NEW.ledger_id
              AND a.account_type = 'EXPENSE'
              AND (b.account_id IS NULL OR COALESCE(a.parent_id, a.account_id) = b.account_id)
              AND e.entry_date >= v_month
              AND e.entry_date <  (v_month + INTERVAL '1 month');
            IF v_spent > b.amount THEN
                RAISE EXCEPTION '엄격 예산 초과: % (사용 %원 > 한도 %원)', b.name, v_spent, b.amount
                    USING ERRCODE = 'check_violation', CONSTRAINT = 'strict_budget';
            END IF;
        END LOOP;
    END IF;
    RETURN NULL;
END
$$;

CREATE TRIGGER trg_line_post
AFTER INSERT ON journal_line
FOR EACH ROW EXECUTE FUNCTION fn_line_post();

-- ===========================================================================
-- 4. RLS 정책 25개 (ERD 2쪽 표 C)
-- ===========================================================================

ALTER TABLE ledger         ENABLE ROW LEVEL SECURITY;
ALTER TABLE ledger_member  ENABLE ROW LEVEL SECURITY;
ALTER TABLE account        ENABLE ROW LEVEL SECURITY;
ALTER TABLE journal_entry  ENABLE ROW LEVEL SECURITY;
ALTER TABLE journal_line   ENABLE ROW LEVEL SECURITY;
ALTER TABLE tag            ENABLE ROW LEVEL SECURITY;
ALTER TABLE entry_tag      ENABLE ROW LEVEL SECURITY;
ALTER TABLE budget         ENABLE ROW LEVEL SECURITY;
ALTER TABLE recurring_rule ENABLE ROW LEVEL SECURITY;

-- ledger (2): INSERT는 create_ledger()로만, DELETE 없음
CREATE POLICY p_ledger_select ON ledger FOR SELECT TO :app_role
    USING (ledger_id IN (SELECT my_ledger_ids()));
CREATE POLICY p_ledger_update ON ledger FOR UPDATE TO :app_role
    USING      (ledger_id IN (SELECT my_ledger_ids('OWNER')))
    WITH CHECK (ledger_id IN (SELECT my_ledger_ids('OWNER')));

-- ledger_member (4): 관리는 OWNER, 대상 행이 OWNER면 불가
CREATE POLICY p_member_select ON ledger_member FOR SELECT TO :app_role
    USING (ledger_id IN (SELECT my_ledger_ids()));
CREATE POLICY p_member_insert ON ledger_member FOR INSERT TO :app_role
    WITH CHECK (ledger_id IN (SELECT my_ledger_ids('OWNER')) AND role <> 'OWNER');
CREATE POLICY p_member_update ON ledger_member FOR UPDATE TO :app_role
    USING      (ledger_id IN (SELECT my_ledger_ids('OWNER')) AND role <> 'OWNER')
    WITH CHECK (ledger_id IN (SELECT my_ledger_ids('OWNER')) AND role <> 'OWNER');
CREATE POLICY p_member_delete ON ledger_member FOR DELETE TO :app_role
    USING (ledger_id IN (SELECT my_ledger_ids('OWNER')) AND role <> 'OWNER');

-- account (3): 시스템 계정은 모두 조회, 관리는 ADMIN / 가계부 계정은 OWNER, 자본 계정은 create_ledger만
CREATE POLICY p_account_select ON account FOR SELECT TO :app_role
    USING (ledger_id IS NULL OR ledger_id IN (SELECT my_ledger_ids()));
CREATE POLICY p_account_insert ON account FOR INSERT TO :app_role
    WITH CHECK ((ledger_id IS NULL AND is_admin())
             OR (ledger_id IN (SELECT my_ledger_ids('OWNER')) AND account_type <> 'EQUITY'));
CREATE POLICY p_account_update ON account FOR UPDATE TO :app_role
    USING      ((ledger_id IS NULL AND is_admin())
             OR (ledger_id IN (SELECT my_ledger_ids('OWNER')) AND account_type <> 'EQUITY'))
    WITH CHECK ((ledger_id IS NULL AND is_admin())
             OR (ledger_id IN (SELECT my_ledger_ids('OWNER')) AND account_type <> 'EQUITY'));

-- journal_entry (2): 기록은 EDITOR 이상(OPENING은 OWNER), 작성자는 본인
CREATE POLICY p_entry_select ON journal_entry FOR SELECT TO :app_role
    USING (ledger_id IN (SELECT my_ledger_ids()));
CREATE POLICY p_entry_insert ON journal_entry FOR INSERT TO :app_role
    WITH CHECK (created_by = app_uid()
                AND ledger_id IN (SELECT my_ledger_ids(CASE WHEN entry_kind = 'OPENING' THEN 'OWNER' ELSE 'EDITOR' END)));

-- journal_line (2)
CREATE POLICY p_line_select ON journal_line FOR SELECT TO :app_role
    USING (ledger_id IN (SELECT my_ledger_ids()));
CREATE POLICY p_line_insert ON journal_line FOR INSERT TO :app_role
    WITH CHECK (ledger_id IN (SELECT my_ledger_ids('EDITOR')));

-- tag (2)
CREATE POLICY p_tag_select ON tag FOR SELECT TO :app_role
    USING (ledger_id IN (SELECT my_ledger_ids()));
CREATE POLICY p_tag_insert ON tag FOR INSERT TO :app_role
    WITH CHECK (ledger_id IN (SELECT my_ledger_ids('EDITOR')));

-- entry_tag (2): 전표가 보이는 사람만 조회, 연결은 EDITOR 이상이고 태그와 전표가 같은 가계부
CREATE POLICY p_entry_tag_select ON entry_tag FOR SELECT TO :app_role
    USING (EXISTS (SELECT 1 FROM journal_entry e WHERE e.entry_id = entry_tag.entry_id));
CREATE POLICY p_entry_tag_insert ON entry_tag FOR INSERT TO :app_role
    WITH CHECK (EXISTS (SELECT 1
                        FROM journal_entry e
                        JOIN tag g ON g.ledger_id = e.ledger_id
                        WHERE e.entry_id = entry_tag.entry_id
                          AND g.tag_id   = entry_tag.tag_id
                          AND e.ledger_id IN (SELECT my_ledger_ids('EDITOR'))));

-- budget (4): 조회는 구성원, 변경은 OWNER
CREATE POLICY p_budget_select ON budget FOR SELECT TO :app_role
    USING (ledger_id IN (SELECT my_ledger_ids()));
CREATE POLICY p_budget_insert ON budget FOR INSERT TO :app_role
    WITH CHECK (ledger_id IN (SELECT my_ledger_ids('OWNER')));
CREATE POLICY p_budget_update ON budget FOR UPDATE TO :app_role
    USING      (ledger_id IN (SELECT my_ledger_ids('OWNER')))
    WITH CHECK (ledger_id IN (SELECT my_ledger_ids('OWNER')));
CREATE POLICY p_budget_delete ON budget FOR DELETE TO :app_role
    USING (ledger_id IN (SELECT my_ledger_ids('OWNER')));

-- recurring_rule (4): 조회는 구성원, 변경은 OWNER
CREATE POLICY p_rr_select ON recurring_rule FOR SELECT TO :app_role
    USING (ledger_id IN (SELECT my_ledger_ids()));
CREATE POLICY p_rr_insert ON recurring_rule FOR INSERT TO :app_role
    WITH CHECK (ledger_id IN (SELECT my_ledger_ids('OWNER')));
CREATE POLICY p_rr_update ON recurring_rule FOR UPDATE TO :app_role
    USING      (ledger_id IN (SELECT my_ledger_ids('OWNER')))
    WITH CHECK (ledger_id IN (SELECT my_ledger_ids('OWNER')));
CREATE POLICY p_rr_delete ON recurring_rule FOR DELETE TO :app_role
    USING (ledger_id IN (SELECT my_ledger_ids('OWNER')));

-- ===========================================================================
-- 5. GRANT (ERD 2쪽 표 D)
-- ===========================================================================

REVOKE ALL ON ALL TABLES    IN SCHEMA :"schema" FROM PUBLIC;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA :"schema" FROM PUBLIC;

\if :single_account
-- 계정 하나 방식: 역할별 GRANT 대신 아래 설정 (소유자가 앱·배치·감사를 모두 맡는다)
-- 1) 소유자에게도 RLS 강제
ALTER TABLE ledger         FORCE ROW LEVEL SECURITY;
ALTER TABLE ledger_member  FORCE ROW LEVEL SECURITY;
ALTER TABLE account        FORCE ROW LEVEL SECURITY;
ALTER TABLE journal_entry  FORCE ROW LEVEL SECURITY;
ALTER TABLE journal_line   FORCE ROW LEVEL SECURITY;
ALTER TABLE tag            FORCE ROW LEVEL SECURITY;
ALTER TABLE entry_tag      FORCE ROW LEVEL SECURITY;
ALTER TABLE budget         FORCE ROW LEVEL SECURITY;
ALTER TABLE recurring_rule FORCE ROW LEVEL SECURITY;
-- 2) BYPASSRLS 대신: application_name 이 moa_rls_bypass 인 연결(배치·감사·시드)만 모든 행
--    (일반 계정은 ALTER FUNCTION … SET 에 사용자 정의 설정을 쓸 수 없어서, 누구나 쓸 수 있는 application_name을 표지로 쓴다)
DO $$
DECLARE t text;
BEGIN
    FOREACH t IN ARRAY ARRAY['ledger','ledger_member','account','journal_entry','journal_line',
                             'tag','entry_tag','budget','recurring_rule'] LOOP
        EXECUTE format('CREATE POLICY p_%s_bypass ON %I FOR ALL TO PUBLIC '
                       'USING (current_setting(''application_name'') = ''moa_rls_bypass'') '
                       'WITH CHECK (current_setting(''application_name'') = ''moa_rls_bypass'')', t, t);
    END LOOP;
END $$;
-- 2-1) 원래 정책 25개도 우회 연결이면 바로 true (CASE로 먼저 판단). 이게 없으면 정책 → my_ledger_ids()
--      → ledger_member 조회 → 다시 정책 … 으로 무한 재귀한다 (OR로 묶인 정책은 순서대로 끊기지 않는다)
DO $$
DECLARE p record; bypass constant text := 'current_setting(''application_name'') = ''moa_rls_bypass''';
BEGIN
    FOR p IN SELECT policyname, tablename, qual, with_check FROM pg_policies
             WHERE schemaname = current_schema() AND policyname NOT LIKE '%\_bypass' LOOP
        IF p.qual IS NOT NULL THEN
            EXECUTE format('ALTER POLICY %I ON %I USING (CASE WHEN %s THEN true ELSE (%s) END)',
                           p.policyname, p.tablename, bypass, p.qual);
        END IF;
        IF p.with_check IS NOT NULL THEN
            EXECUTE format('ALTER POLICY %I ON %I WITH CHECK (CASE WHEN %s THEN true ELSE (%s) END)',
                           p.policyname, p.tablename, bypass, p.with_check);
        END IF;
    END LOOP;
END $$;
-- 3) SECURITY DEFINER 함수는 원래 "RLS가 적용되지 않는 소유자"로 돌았다 → 함수 안에서만 우회를 켠다
DO $$
DECLARE f regprocedure;
BEGIN
    FOR f IN SELECT p.oid::regprocedure FROM pg_proc p
             WHERE p.pronamespace = current_schema()::regnamespace AND p.prosecdef LOOP
        EXECUTE format('ALTER FUNCTION %s SET application_name = ''moa_rls_bypass''', f);
    END LOOP;
END $$;
\else
-- moa_app: 최소 권한. 원장은 SELECT·INSERT만, balance·password_hash 컬럼 쓰기/읽기 불가
GRANT SELECT (user_id, email, display_name, system_role, created_at) ON app_user TO moa_app;
GRANT INSERT (email, password_hash, display_name)                    ON app_user TO moa_app;
GRANT SELECT, UPDATE (name)                                          ON ledger TO moa_app;
GRANT SELECT, INSERT, UPDATE (role), DELETE                          ON ledger_member TO moa_app;
GRANT SELECT                                                         ON account TO moa_app;
GRANT INSERT (ledger_id, parent_id, name, account_type, wallet_type, sort_order) ON account TO moa_app;
GRANT UPDATE (name, sort_order, is_active)                           ON account TO moa_app;
GRANT SELECT                                                         ON journal_entry TO moa_app;
GRANT INSERT (ledger_id, entry_date, entry_kind, description, merchant,
              reverses_entry_id, amends_entry_id, request_id, created_by) ON journal_entry TO moa_app;
GRANT SELECT                                                         ON journal_line TO moa_app;
GRANT INSERT (entry_id, ledger_id, line_no, account_id, debit, credit) ON journal_line TO moa_app;
GRANT SELECT, INSERT (ledger_id, name)                               ON tag TO moa_app;
GRANT SELECT, INSERT                                                 ON entry_tag TO moa_app;
GRANT SELECT, DELETE                                                 ON budget TO moa_app;
GRANT INSERT (ledger_id, budget_month, account_id, amount, alert_ratio, is_strict, created_by) ON budget TO moa_app;
GRANT UPDATE (amount, alert_ratio, is_strict, updated_at)            ON budget TO moa_app;
GRANT SELECT, DELETE                                                 ON recurring_rule TO moa_app;
GRANT INSERT (ledger_id, entry_kind, wallet_account_id, category_account_id, amount,
              day_of_month, start_month, end_month, next_run_date, description, created_by) ON recurring_rule TO moa_app;
GRANT UPDATE (amount, day_of_month, end_month, description, is_active) ON recurring_rule TO moa_app;

GRANT EXECUTE ON FUNCTION app_uid(), my_ledger_ids(text), is_admin(),
                          auth_password_hash(text), create_ledger(text) TO moa_app;

-- moa_batch: RLS 우회. 전체 조회(해시 제외), 전표·라인 INSERT, 정기 규칙 다음 실행일 갱신
GRANT SELECT (user_id, email, display_name, system_role, created_at) ON app_user TO moa_batch;
GRANT SELECT ON ledger, ledger_member, account, journal_entry, journal_line,
                tag, entry_tag, budget, recurring_rule TO moa_batch;
GRANT INSERT (ledger_id, entry_date, entry_kind, description, recurring_id, created_by) ON journal_entry TO moa_batch;
GRANT INSERT (entry_id, ledger_id, line_no, account_id, debit, credit) ON journal_line TO moa_batch;
GRANT UPDATE (next_run_date, is_active) ON recurring_rule TO moa_batch;

-- moa_audit: RLS 우회, 읽기 전용(해시 제외)
GRANT SELECT (user_id, email, display_name, system_role, created_at) ON app_user TO moa_audit;
GRANT SELECT ON ledger, ledger_member, account, journal_entry, journal_line,
                tag, entry_tag, budget, recurring_rule TO moa_audit;
\endif

COMMIT;
