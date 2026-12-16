"""화면 라우트 (FEAT-13, ADR 2026-12-16-01: FastAPI + Jinja2 + fetch).

페이지 라우트는 HTML 뼈대만 돌려주고, 데이터는 화면의 JS가 JSON API(/api/…)로 불러온다.
버튼 숨김(역할별)은 편의 기능일 뿐이고, 권한 판정은 API 뒤의 DB(RLS)가 한다(SC-11).
"""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, Depends, Path as PathParam, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from . import db
from .api.deps import SESSION_KEYS, SessionUser, get_conn
from .services.auth import get_member_role

BASE = Path(__file__).resolve().parent
templates = Jinja2Templates(directory=BASE / "templates")
router = APIRouter(include_in_schema=False)

ROLE_LABEL = {"OWNER": "소유자", "EDITOR": "편집자", "VIEWER": "조회자"}
templates.env.globals["ROLE_LABEL"] = ROLE_LABEL


class LoginRequired(Exception):
    def __init__(self, next_url: str):
        self.next_url = next_url


def page_user(request: Request) -> SessionUser:
    s = request.session
    if not all(k in s for k in SESSION_KEYS):
        raise LoginRequired(request.url.path + (f"?{request.url.query}" if request.url.query else ""))
    return SessionUser(int(s["uid"]), s["name"], s["role"])


def login_redirect(_: Request, exc: LoginRequired) -> RedirectResponse:
    return RedirectResponse(f"/signin?next={quote(exc.next_url)}", status_code=303)


User = Annotated[SessionUser, Depends(page_user)]


def render(request: Request, name: str, user: SessionUser | None, status_code: int = 200, **ctx) -> HTMLResponse:
    return templates.TemplateResponse(request, name, {"user": user, **ctx}, status_code=status_code)


def ledger_page(request: Request, user: User, ledger_id: Annotated[int, PathParam(gt=0)],
                conn=Depends(get_conn)) -> dict:
    """가계부 화면 공통: 구성원 확인 + 이름·역할 (아니면 403 화면)."""
    with db.transaction(conn, user.user_id, read_only=True) as cur:
        role = get_member_role(cur, ledger_id)
        name = cur.execute("SELECT name FROM ledger WHERE ledger_id = $1", [ledger_id]).fetchone() if role else None
    if role is None:
        raise PageError(403, "이 가계부의 구성원이 아닙니다")
    return {"user": user, "ledger": {"id": ledger_id, "name": name["name"], "role": role,
                                     "can_write": role in ("OWNER", "EDITOR"), "is_owner": role == "OWNER"}}


class PageError(Exception):
    def __init__(self, status: int, message: str):
        self.status, self.message = status, message


def page_error(request: Request, exc: PageError) -> HTMLResponse:
    user = None
    s = request.session
    if all(k in s for k in SESSION_KEYS):
        user = SessionUser(int(s["uid"]), s["name"], s["role"])
    return render(request, "error.html", user, status_code=exc.status, status=exc.status, message=exc.message)


Ledger = Annotated[dict, Depends(ledger_page)]


# --- 로그인 전 ---------------------------------------------------------------------
@router.get("/signin", response_class=HTMLResponse)
def signin(request: Request, next: str = "/"):  # noqa: A002
    safe_next = next if next.startswith("/") and not next.startswith("//") else "/"
    return render(request, "signin.html", None, next=safe_next)


@router.get("/signup", response_class=HTMLResponse)
def signup(request: Request):
    return render(request, "signup.html", None)


# --- 로그인 후 ---------------------------------------------------------------------
@router.get("/", response_class=HTMLResponse)
def home(request: Request, user: User):
    return render(request, "index.html", user)


@router.get("/ledgers/{ledger_id}", response_class=HTMLResponse)
def ledger_home(request: Request, ctx: Ledger):
    return render(request, "ledger_home.html", ctx["user"], ledger=ctx["ledger"],
                  month=date.today().replace(day=1).isoformat())


@router.get("/ledgers/{ledger_id}/entries", response_class=HTMLResponse)
def entries(request: Request, ctx: Ledger):
    return render(request, "entries.html", ctx["user"], ledger=ctx["ledger"])


@router.get("/ledgers/{ledger_id}/entries/{entry_id}", response_class=HTMLResponse)
def entry_detail(request: Request, ctx: Ledger, entry_id: Annotated[int, PathParam(gt=0)]):
    return render(request, "entry_detail.html", ctx["user"], ledger=ctx["ledger"], entry_id=entry_id)


@router.get("/ledgers/{ledger_id}/budgets", response_class=HTMLResponse)
def budgets_now(ctx: Ledger):
    return RedirectResponse(f"/ledgers/{ctx['ledger']['id']}/budgets/{date.today():%Y-%m}", status_code=303)


@router.get("/ledgers/{ledger_id}/budgets/{month}", response_class=HTMLResponse)
def budgets(request: Request, ctx: Ledger, month: Annotated[str, PathParam(pattern=r"^\d{4}-\d{2}$")]):
    return render(request, "budgets.html", ctx["user"], ledger=ctx["ledger"], month=month)


@router.get("/ledgers/{ledger_id}/report", response_class=HTMLResponse)
def report(request: Request, ctx: Ledger, month: str | None = None):
    m = month if month and len(month) == 7 else f"{date.today():%Y-%m}"
    return render(request, "report.html", ctx["user"], ledger=ctx["ledger"], month=m)


@router.get("/ledgers/{ledger_id}/settings", response_class=HTMLResponse)
def settings(request: Request, ctx: Ledger):
    return render(request, "settings.html", ctx["user"], ledger=ctx["ledger"])


@router.get("/admin", response_class=HTMLResponse)
def admin(request: Request, user: User):
    if not user.is_admin:
        raise PageError(403, "관리자만 사용할 수 있습니다")
    return render(request, "admin.html", user)
