"""JSON API for cards, reward rules, best-card lookup and the rewards report."""

from __future__ import annotations

import datetime as dt
from typing import Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field

from spendmax import card_balances, history, merchants, rewards
from spendmax.db import transaction
from spendmax.routes_spending import parse_money
from spendmax.web import get_conn, get_gateway

router = APIRouter(prefix="/api")

# "1.5" -> 150, "1.25" -> 125: same exact parsing as money, scaled by 100.
parse_x100 = parse_money


def optional_money(text: str | None) -> int | None:
    return parse_money(text) if text and text.strip() else None


class CardIn(BaseModel):
    name: str = Field(max_length=60)
    issuer: str | None = Field(default=None, max_length=60)
    account_id: int | None = None
    annual_fee: str = Field(default="0", max_length=20)
    cents_per_point: str = Field(default="1", max_length=10)


class CardPatch(BaseModel):
    name: str | None = Field(default=None, max_length=60)
    issuer: str | None = Field(default=None, max_length=60)
    account_id: int | None = None
    unlink_account: bool = False
    annual_fee: str | None = Field(default=None, max_length=20)
    cents_per_point: str | None = Field(default=None, max_length=10)
    # For these, "" clears the value.
    apr: str | None = Field(default=None, max_length=10)
    credit_limit: str | None = Field(default=None, max_length=20)
    balance: str | None = Field(default=None, max_length=20)
    promo_end_date: str | None = Field(default=None, max_length=10)
    interest: Literal["auto", "yes", "no"] | None = None
    promo_excludes_purchases: bool | None = None
    confirmed: bool = False


class RewardRuleIn(BaseModel):
    match_category: str | None = Field(default=None, max_length=80)
    multiplier: str = Field(max_length=10)
    cap: str | None = Field(default=None, max_length=20)
    cap_period: Literal["month", "quarter", "year"] | None = None
    start_date: str | None = None
    end_date: str | None = None


@router.get("/cards")
def get_cards(conn=Depends(get_conn)) -> dict:
    return {"cards": rewards.list_cards(conn), "accounts": rewards.card_accounts(conn)}


@router.post("/cards")
def post_card(body: CardIn, conn=Depends(get_conn)) -> dict:
    return {"id": rewards.create_card(
        conn, body.name, body.issuer, body.account_id,
        parse_money(body.annual_fee), parse_x100(body.cents_per_point))}


@router.post("/cards/refresh-balances")
def refresh_balances(conn=Depends(get_conn), gateway=Depends(get_gateway)) -> dict:
    return card_balances.refresh(conn, gateway)


@router.get("/history")
def get_history(days: int = Query(default=90, ge=1, le=3660), conn=Depends(get_conn)) -> dict:
    return history.report(conn, days)


@router.patch("/cards/{card_id}")
def patch_card(card_id: int, body: CardPatch, conn=Depends(get_conn)) -> dict:
    fields = {}
    if body.name is not None:
        fields["name"] = body.name.strip()
    if body.issuer is not None:
        fields["issuer"] = body.issuer.strip() or None
    if body.unlink_account:
        fields["account_id"] = None
    elif body.account_id is not None:
        fields["account_id"] = body.account_id
    if body.annual_fee is not None:
        fields["annual_fee_cents"] = parse_money(body.annual_fee)
    if body.cents_per_point is not None:
        fields["cents_per_point_x100"] = parse_x100(body.cents_per_point)
    if body.apr is not None:
        fields["apr_x100"] = optional_money(body.apr)
    if body.credit_limit is not None:
        fields["credit_limit_cents"] = optional_money(body.credit_limit)
    if body.balance is not None:
        fields["balance_cents"] = optional_money(body.balance)
        fields["balance_date"] = dt.date.today().isoformat() if body.balance.strip() else None
    if body.promo_end_date is not None:
        fields["promo_end_date"] = body.promo_end_date.strip() or None
    if body.promo_excludes_purchases is not None:
        fields["promo_excludes_purchases"] = int(body.promo_excludes_purchases)
    if body.interest is not None:
        fields["interest_override"] = {"auto": None, "yes": 1, "no": 0}[body.interest]
    if body.confirmed:
        fields["to_confirm"] = None
    with transaction(conn):
        rewards.update_card(conn, card_id, **fields)
        if fields.get("balance_cents") is not None:
            history.record_card(conn, card_id, fields["balance_date"])
    return {"ok": True}


@router.delete("/cards/{card_id}")
def remove_card(card_id: int, conn=Depends(get_conn)) -> dict:
    rewards.delete_card(conn, card_id)
    return {"ok": True}


@router.post("/cards/{card_id}/rules")
def post_reward_rule(card_id: int, body: RewardRuleIn, conn=Depends(get_conn)) -> dict:
    return {"id": rewards.add_rule(
        conn, card_id, body.match_category, parse_x100(body.multiplier),
        optional_money(body.cap), body.cap_period, body.start_date or None, body.end_date or None)}


@router.delete("/reward-rules/{rule_id}")
def remove_reward_rule(rule_id: int, conn=Depends(get_conn)) -> dict:
    rewards.delete_rule(conn, rule_id)
    return {"ok": True}


class MerchantCategoryIn(BaseModel):
    merchant: str = Field(max_length=80)
    category: str = Field(max_length=80)


@router.get("/merchant-category")
def get_merchant_category(merchant: str = "", conn=Depends(get_conn)) -> dict:
    return {"match": merchants.lookup(conn, merchant[:80])}


@router.put("/merchant-category")
def put_merchant_category(body: MerchantCategoryIn, conn=Depends(get_conn)) -> dict:
    merchants.save(conn, body.merchant, body.category)
    return {"ok": True}


@router.get("/lookup-options")
def get_lookup_options(conn=Depends(get_conn)) -> dict:
    return {"categories": rewards.category_options(conn), "merchants": merchants.suggestions(conn)}


@router.get("/best-card")
def get_best_card(category: str | None = None, amount: str = "100", date: str | None = None,
                  conn=Depends(get_conn)) -> dict:
    return {"ranking": rewards.best_cards(conn, (category or "").strip().upper() or None, parse_money(amount), date)}


@router.get("/rewards/{month}")
def get_rewards(month: str, conn=Depends(get_conn)) -> dict:
    return rewards.rewards_report(conn, month)
