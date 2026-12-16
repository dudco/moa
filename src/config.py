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


@lru_cache
def get_settings() -> Settings:
    env = os.environ.get("MOA_ENV", "dev")
    secret = os.environ.get("MOA_SECRET_KEY", "")
    if not secret:
        if env != "dev":
            raise RuntimeError("MOA_SECRET_KEY가 필요합니다 (32바이트 이상 난수)")
        secret = _DEV_SECRET
    return Settings(
        app_url=os.environ.get("MOA_APP_URL", "postgresql://moa_app:app-dev@localhost:5432/moa"),
        batch_url=os.environ.get("MOA_BATCH_URL", "postgresql://moa_batch:batch-dev@localhost:5432/moa"),
        audit_url=os.environ.get("MOA_AUDIT_URL", "postgresql://moa_audit:audit-dev@localhost:5432/moa"),
        secret_key=secret,
        env=env,
        test_mode=os.environ.get("MOA_TEST_MODE", "0") == "1",
        cookie_secure=os.environ.get("MOA_COOKIE_SECURE", "0" if env == "dev" else "1") == "1",
    )
