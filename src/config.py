"""환경변수 설정 (.env.example 참고)."""

from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache

_DEV_SECRET = "dev-only-secret-key-change-me-0123456789"


@dataclass(frozen=True)
class Settings:
    app_url: str
    batch_url: str
    audit_url: str
    secret_key: str
    env: str          # dev | prod
    test_mode: bool   # X-Moa-Fault / X-Moa-Pause 허용
    cookie_secure: bool = False  # 세션 쿠키 Secure(HTTPS 전용). 기본: prod 켬, dev 끔

    @property
    def is_dev(self) -> bool:
        return self.env == "dev"


def _single_account_urls(url: str, schema: str) -> tuple[str, str, str]:
    """계정 하나 방식 (MOA_DB_URL): DB 계정을 새로 만들 수 없는 서버에서 한 계정으로 앱·배치·감사 연결을 만든다.

    역할 대신 접속 옵션으로 나눈다 (migrations/0002_schema.sql 의 single_account 참고):
      앱   search_path, lock_timeout 3s          → RLS 적용 (FORCE ROW LEVEL SECURITY)
      배치 + application_name=moa_rls_bypass     → BYPASSRLS 대신
      감사 + application_name=moa_rls_bypass, 읽기 전용 트랜잭션
    """
    from psycopg.conninfo import make_conninfo

    base = f"-c search_path={schema} -c random_page_cost=1.1"
    return (
        make_conninfo(url, options=f"{base} -c lock_timeout=3s", application_name="moa_app"),
        make_conninfo(url, options=f"{base} -c lock_timeout=3s", application_name="moa_rls_bypass"),
        make_conninfo(url, options=f"{base} -c default_transaction_read_only=on",
                      application_name="moa_rls_bypass"),
    )


@lru_cache
def get_settings() -> Settings:
    env = os.environ.get("MOA_ENV", "dev")
    secret = os.environ.get("MOA_SECRET_KEY", "")
    if not secret:
        if env != "dev":
            raise RuntimeError("MOA_SECRET_KEY가 필요합니다 (32바이트 이상 난수)")
        secret = _DEV_SECRET
    if os.environ.get("MOA_DB_URL"):
        app_url, batch_url, audit_url = _single_account_urls(
            os.environ["MOA_DB_URL"], os.environ.get("MOA_DB_SCHEMA", "moa"))
    else:
        app_url = os.environ.get("MOA_APP_URL", "postgresql://moa_app:app-dev@localhost:5432/moa")
        batch_url = os.environ.get("MOA_BATCH_URL", "postgresql://moa_batch:batch-dev@localhost:5432/moa")
        audit_url = os.environ.get("MOA_AUDIT_URL", "postgresql://moa_audit:audit-dev@localhost:5432/moa")
    return Settings(
        app_url=app_url,
        batch_url=batch_url,
        audit_url=audit_url,
        secret_key=secret,
        env=env,
        test_mode=os.environ.get("MOA_TEST_MODE", "0") == "1",
        cookie_secure=os.environ.get("MOA_COOKIE_SECURE", "0" if env == "dev" else "1") == "1",
    )
