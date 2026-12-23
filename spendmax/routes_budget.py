"""JSON API for budgeting: categories, rules, allocations, transactions, sync.

Money arrives as decimal strings ("12.34") and is converted to cents on the
server, so the browser never does float math on amounts. Money leaves as
integer cents.
"""

from __future__ import annotations

from dataclasses import asdict
from typing import Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from spendmax import budget, categories, overview, sync
from spendmax.errors import UserError
from spendmax.money import to_cents
from spendmax.web import get_conn, get_gateway

router = APIRouter(prefix="/api")

Kind = Literal["expense", "income", "excluded"]


def parse_money(text: str) -> int:
    cleaned = text.strip().replace(",", "").replace("$", "") or "0"
    try:
        return to_cents(cleaned)
    except ValueError:
        raise UserError(f"not a valid amount: {text!r}") from None


# --- categories & rules --------------------------------------------------

class NewCategory(BaseModel):
    name: str = Field(max_length=60)
    group_name: str | None = Field(default=None, max_length=60)
    kind: Kind = "expense"


class CategoryPatch(BaseModel):
    name: str | None = Field(default=None, max_length=60)
    group_name: str | None = Field(default=None, max_length=60)
    kind: Kind | None = None
    archived: bool | None = None


class RuleIn(BaseModel):
    plaid_category: str = Field(max_length=80)
    category_id: int


@router.get("/categories")
def get_categories(conn=Depends(get_conn)) -> dict:
    return {"categories": categories.list_categories(conn)}


@router.post("/categories")
def post_category(body: NewCategory, conn=Depends(get_conn)) -> dict:
    return {"id": categories.create_category(conn, body.name, body.group_name, body.kind)}


@router.patch("/categories/{category_id}")
def patch_category(category_id: int, body: CategoryPatch, conn=Depends(get_conn)) -> dict:
    categories.update_category(conn, category_id, **body.model_dump(exclude_none=True))
    return {"ok": True}


@router.post("/categories/seed")
def seed(conn=Depends(get_conn)) -> dict:
    categories.seed_defaults(conn)
    return {"ok": True}


@router.get("/rules")
def get_rules(conn=Depends(get_conn)) -> dict:
    return {"rules": categories.list_rules(conn), "plaid_categories": categories.known_plaid_categories(conn)}


@router.put("/rules")
def put_rule(body: RuleIn, conn=Depends(get_conn)) -> dict:
    categories.set_rule(conn, body.plaid_category, body.category_id)
    return {"ok": True}


@router.delete("/rules/{plaid_category}")
def remove_rule(plaid_category: str, conn=Depends(get_conn)) -> dict:
    categories.delete_rule(conn, plaid_category)
    return {"ok": True}


# --- overview ------------------------------------------------------------

@router.get("/overview/{month}")
def get_overview(month: str, conn=Depends(get_conn)) -> dict:
    return overview.overview(conn, month)


# --- budget --------------------------------------------------------------

class AllocationIn(BaseModel):
    amount: str = Field(max_length=20)


class StartIn(BaseModel):
    start_month: str | None = None
    starting_funds: str = Field(default="0", max_length=20)


@router.get("/budget/{month}")
def get_budget(month: str, conn=Depends(get_conn)) -> dict:
    result = budget.month_budget(conn, month)
    return asdict(result) | {"prev": budget.shift_month(month, -1), "next": budget.shift_month(month, 1)}


@router.put("/allocations/{month}/{category_id}")
def put_allocation(month: str, category_id: int, body: AllocationIn, conn=Depends(get_conn)) -> dict:
    budget.set_allocation(conn, month, category_id, parse_money(body.amount))
    return {"ok": True}


@router.get("/settings/start")
def get_start(conn=Depends(get_conn)) -> dict:
    start, funds = budget.get_start(conn)
    return {"start_month": start, "starting_funds_cents": funds}


@router.put("/settings/start")
def put_start(body: StartIn, conn=Depends(get_conn)) -> dict:
    budget.set_start(conn, body.start_month or None, parse_money(body.starting_funds))
    return {"ok": True}


# --- transactions & sync -------------------------------------------------

class TxnCategoryIn(BaseModel):
    category_id: int | None


@router.get("/transactions/{month}")
def get_transactions(month: str, uncategorized: bool = False, conn=Depends(get_conn)) -> dict:
    return {"transactions": budget.list_transactions(conn, month, uncategorized)}


@router.put("/transactions/{transaction_id}/category")
def put_txn_category(transaction_id: int, body: TxnCategoryIn, conn=Depends(get_conn)) -> dict:
    categories.set_transaction_category(conn, transaction_id, body.category_id)
    return {"ok": True}


@router.post("/sync")
def post_sync(conn=Depends(get_conn), gateway=Depends(get_gateway)) -> dict:
    return {"results": [asdict(r) for r in sync.sync_all(conn, gateway)]}
