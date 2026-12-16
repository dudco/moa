"""인증 API: POST /api/auth/signup · signin · signout."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Request, Response, status
from pydantic import BaseModel, Field, StringConstraints

from .. import db
from ..services import auth as svc
from .deps import Conn

router = APIRouter(prefix="/api/auth", tags=["auth"])

Email = Annotated[str, StringConstraints(strip_whitespace=True, max_length=254,
                                         pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")]


class SignupIn(BaseModel):
    email: Email
    password: str = Field(min_length=svc.MIN_PASSWORD, max_length=200)
    display_name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=30)]


class SignupOut(BaseModel):
    user_id: int
    display_name: str


class SigninIn(BaseModel):
    email: Email
    password: str = Field(min_length=1, max_length=200)


class SigninOut(BaseModel):
    user_id: int
    display_name: str
    system_role: str


@router.post("/signup", status_code=status.HTTP_201_CREATED, response_model=SignupOut)
def signup(body: SignupIn, conn: Conn) -> SignupOut:
    with db.transaction(conn, None) as cur:
        user_id = svc.signup(cur, body.email, body.password, body.display_name)
    return SignupOut(user_id=user_id, display_name=body.display_name)


@router.post("/signin", response_model=SigninOut)
def signin(body: SigninIn, request: Request, conn: Conn) -> SigninOut:
    with db.transaction(conn, None, read_only=True) as cur:
        user = svc.signin(cur, body.email, body.password)
    request.session.clear()  # 세션 고정 방지: 로그인할 때마다 새 세션
    request.session.update(uid=user.user_id, name=user.display_name, role=user.system_role)
    return SigninOut(user_id=user.user_id, display_name=user.display_name, system_role=user.system_role)


@router.post("/signout", status_code=status.HTTP_204_NO_CONTENT)
def signout(request: Request) -> Response:
    svc.signout(request)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
