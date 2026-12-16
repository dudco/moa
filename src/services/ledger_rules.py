"""분개 규칙 (FUNC-16). DB 접근 없는 순수 함수.

| 유형     | 차변                 | 대변                 |
|----------|----------------------|----------------------|
| EXPENSE  | 비용 계정들(분할)    | 결제 지갑            |
| INCOME   | 입금 지갑            | 수익 계정들(분할)    |
| TRANSFER | 받는 지갑            | 보내는 지갑          |
| OPENING  | 지갑(카드면 자본)    | 자본(카드면 카드)    |

차변 합 = 대변 합을 여기서 먼저 확인하지만, 최종 검사는 DB 지연 트리거(entry_balanced)다.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace

from ..errors import ValidationFailed

MAX_AMOUNT = 1_000_000_000_000          # ck_line_amount 상한 (1조 원)
KINDS = ("EXPENSE", "INCOME", "TRANSFER", "OPENING")


@dataclass(frozen=True)
class Line:
    account_id: int
    debit: int = 0
    credit: int = 0

    def as_dict(self) -> dict:
        return {"account_id": self.account_id, "debit": self.debit, "credit": self.credit}


def _check_amount(amount: int, field: str) -> None:
    if not isinstance(amount, int) or amount <= 0 or amount > MAX_AMOUNT:
        raise ValidationFailed(detail=[{"field": field, "message": f"금액은 1원 이상 {MAX_AMOUNT:,}원 이하여야 합니다"}])


def build_lines(kind: str, wallet_id: int, splits: Sequence[tuple[int, int]],
                to_wallet_id: int | None = None, *, liability: bool = False) -> list[Line]:
    """유형별 분개 라인을 만든다.

    splits: [(계정 id, 금액)]. TRANSFER는 [(아무 값, 금액)] 한 개 또는 금액만 쓰고, OPENING은 [(자본 계정 id, 금액)].
    liability: OPENING에서 지갑이 카드(부채)이면 True — 차대가 반대.
    """
    if kind not in KINDS:
        raise ValidationFailed(detail=[{"field": "kind", "message": f"알 수 없는 유형입니다: {kind}"}])
    if not splits:
        raise ValidationFailed(detail=[{"field": "splits", "message": "금액을 입력하세요"}])
    for i, (_, amount) in enumerate(splits):
        _check_amount(amount, f"splits.{i}.amount")
    total = sum(a for _, a in splits)
    _check_amount(total, "amount")

    if kind in ("EXPENSE", "INCOME"):
        ids = [a for a, _ in splits]
        if len(set(ids)) != len(ids):
            raise ValidationFailed(detail=[{"field": "splits", "message": "같은 계정을 두 번 쓸 수 없습니다"}])
        if wallet_id in ids:
            raise ValidationFailed(detail=[{"field": "splits", "message": "지갑을 분류 계정으로 쓸 수 없습니다"}])
        if kind == "EXPENSE":
            return [Line(wallet_id, credit=total)] + [Line(a, debit=amt) for a, amt in splits]
        return [Line(wallet_id, debit=total)] + [Line(a, credit=amt) for a, amt in splits]

    if kind == "TRANSFER":
        if to_wallet_id is None:
            raise ValidationFailed(detail=[{"field": "to_wallet_id", "message": "받는 지갑을 고르세요"}])
        if to_wallet_id == wallet_id:
            raise ValidationFailed(detail=[{"field": "to_wallet_id", "message": "보내는 지갑과 받는 지갑이 같습니다"}])
        return [Line(wallet_id, credit=total), Line(to_wallet_id, debit=total)]

    # OPENING
    if len(splits) != 1:
        raise ValidationFailed(detail=[{"field": "splits", "message": "기초 잔액 전표는 자본 계정 하나만 씁니다"}])
    equity_id = splits[0][0]
    if liability:
        return [Line(wallet_id, credit=total), Line(equity_id, debit=total)]
    return [Line(wallet_id, debit=total), Line(equity_id, credit=total)]


def check_balanced(lines: Sequence[Line]) -> None:
    dr = sum(x.debit for x in lines)
    cr = sum(x.credit for x in lines)
    if dr != cr:
        raise ValidationFailed(f"차변 합계({dr})와 대변 합계({cr})가 다릅니다")


def inject_unbalanced(lines: Sequence[Line], diff: int = 1000) -> list[Line]:
    """테스트 장애 주입(X-Moa-Fault: unbalanced): 첫 차변 라인을 diff만큼 줄인다 — '서버 버그' 흉내."""
    out = list(lines)
    for i, x in enumerate(out):
        if x.debit > diff:
            out[i] = replace(x, debit=x.debit - diff)
            break
    return out
