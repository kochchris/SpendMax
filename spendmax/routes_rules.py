"""JSON API for merchant rules: drafts, CSV import, preview and apply."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from spendmax import categories, rules
from spendmax.web import get_conn

router = APIRouter(prefix="/api")


class MerchantRuleIn(BaseModel):
    pattern: str = Field(max_length=80)
    match_on: Literal["name", "bank"] = "name"
    direction: Literal["any", "in", "out"] = "any"
    scope: Literal["any", "cash", "card"] = "any"
    action: Literal["category", "review", "payment"] = "category"
    category_id: int | None = None


class RulesFile(BaseModel):
    csv: str = Field(max_length=200_000)


class MergeIn(BaseModel):
    into_id: int


@router.get("/merchant-rules")
def get_merchant_rules(conn=Depends(get_conn)) -> dict:
    return {"rules": rules.list_rules(conn), "enabled": rules.is_enabled(conn)}


@router.post("/merchant-rules")
def post_merchant_rule(body: MerchantRuleIn, conn=Depends(get_conn)) -> dict:
    return {"id": rules.add_draft(conn, **body.model_dump())}


@router.delete("/merchant-rules/{rule_id}")
def remove_merchant_rule(rule_id: int, conn=Depends(get_conn)) -> dict:
    rules.delete_rule(conn, rule_id)
    return {"ok": True}


@router.post("/merchant-rules/import")
def import_rules(body: RulesFile, conn=Depends(get_conn)) -> dict:
    return rules.import_csv(conn, body.csv)


@router.post("/merchant-rules/preview/{month}")
def preview_rules(month: str, conn=Depends(get_conn)) -> dict:
    return rules.preview(conn, month)


@router.post("/merchant-rules/apply")
def apply_rules(conn=Depends(get_conn)) -> dict:
    return rules.apply(conn)


@router.post("/categories/{category_id}/merge")
def merge_bucket(category_id: int, body: MergeIn, conn=Depends(get_conn)) -> dict:
    categories.merge_payment_bucket(conn, category_id, body.into_id)
    return {"ok": True}
