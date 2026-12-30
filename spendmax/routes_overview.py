"""JSON API for the Overview: today's numbers, targets, accounts and bills."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from spendmax import bills, cash, overview, taxes
from spendmax.routes_spending import parse_money
from spendmax.web import get_conn

router = APIRouter(prefix="/api")


class TargetIn(BaseModel):
    amount: str = Field(max_length=20)


class ChoicesIn(BaseModel):
    cash_account_ids: list[int]
    buffer_account_id: int | None
    delivery_category_id: int | None
    tax_vault_account_id: int | None = None  # left out = no change


class BillIn(BaseModel):
    name: str = Field(max_length=60)
    amount: str = Field(max_length=20)
    due_day: int
    card_id: int | None = None
    payment_type: Literal["minimum", "statement", "adjusted", "fixed"]
    amount_source: Literal["manual", "current"]


@router.get("/overview/{month}")
def get_overview(month: str, conn=Depends(get_conn)) -> dict:
    return overview.overview(conn, month)


@router.put("/targets/{key}")
def put_target(key: str, body: TargetIn, conn=Depends(get_conn)) -> dict:
    cash.set_target(conn, key, parse_money(body.amount))
    return {"ok": True}


@router.put("/overview-choices")
def put_choices(body: ChoicesIn, conn=Depends(get_conn)) -> dict:
    if "tax_vault_account_id" in body.model_fields_set:
        taxes.choose_vault(conn, body.tax_vault_account_id)
    cash.choose(conn, body.cash_account_ids, body.buffer_account_id, body.delivery_category_id)
    return {"ok": True}


@router.post("/bills")
def post_bill(body: BillIn, conn=Depends(get_conn)) -> dict:
    return {"id": bills.save_bill(conn, body.name, parse_money(body.amount), body.due_day, body.card_id,
                                  payment_type=body.payment_type, amount_source=body.amount_source)}


@router.put("/bills/{bill_id}")
def put_bill(bill_id: int, body: BillIn, conn=Depends(get_conn)) -> dict:
    bills.save_bill(conn, body.name, parse_money(body.amount), body.due_day, body.card_id, bill_id,
                    body.payment_type, body.amount_source)
    return {"ok": True}


@router.delete("/bills/{bill_id}")
def remove_bill(bill_id: int, conn=Depends(get_conn)) -> dict:
    bills.delete_bill(conn, bill_id)
    return {"ok": True}
