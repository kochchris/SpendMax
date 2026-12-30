"""JSON API for the Forecast page."""

from __future__ import annotations

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from spendmax import forecast
from spendmax.routes_rewards import optional_money
from spendmax.web import get_conn

router = APIRouter(prefix="/api")


class IncomeIn(BaseModel):
    delivery_weekly: str = Field(max_length=20)  # "" is $0
    paycheck: str = Field(max_length=20)
    paycheck_date: str | None = Field(default=None, max_length=10)
    paycheck_every_days: int = 14


@router.get("/forecast")
def get_forecast(conn=Depends(get_conn)) -> dict:
    return forecast.report(conn)


@router.put("/forecast-income")
def put_income(body: IncomeIn, conn=Depends(get_conn)) -> dict:
    forecast.save_income(conn, optional_money(body.delivery_weekly) or 0, optional_money(body.paycheck) or 0,
                         body.paycheck_date, body.paycheck_every_days)
    return {"ok": True}
