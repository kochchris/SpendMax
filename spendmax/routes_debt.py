"""JSON API for the Debt page, which only reads. Its plan and loan APRs are edited in Overview's Settings."""

from __future__ import annotations

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from spendmax import debt
from spendmax.routes_rewards import optional_money
from spendmax.web import get_conn

router = APIRouter(prefix="/api")


class PlanIn(BaseModel):
    decision_date: str = Field(max_length=10)
    payoff_queue: str = Field(max_length=1000)


class LoanAprIn(BaseModel):
    apr: str = Field(max_length=10)  # "" clears it


@router.get("/debt")
def get_debt(conn=Depends(get_conn)) -> dict:
    return debt.report(conn)


@router.put("/debt-plan")
def put_debt_plan(body: PlanIn, conn=Depends(get_conn)) -> dict:
    debt.save_plan(conn, body.decision_date, body.payoff_queue)
    return {"ok": True}


@router.put("/loans/{account_id}/apr")
def put_loan_apr(account_id: int, body: LoanAprIn, conn=Depends(get_conn)) -> dict:
    debt.set_loan_apr(conn, account_id, optional_money(body.apr))
    return {"ok": True}
