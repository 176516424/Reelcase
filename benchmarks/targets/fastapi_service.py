"""Benchmark Target 1: FastAPI + Pydantic + SQLAlchemy 风格业务服务。"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass
class OrderCreate:
    tenant: str
    amount: int
    currency: str = "USD"


class Depends:
    def __init__(self, dependency):
        self.dependency = dependency


def get_tax_rate() -> float:
    return 0.1


def create_order_record(
    db,
    payload: OrderCreate,
    tax_rate: float = Depends(get_tax_rate),
) -> dict:
    existing = db.query("orders").filter(payload.tenant).first()
    total = round(payload.amount * (1.0 + tax_rate), 2)
    return {
        "tenant": payload.tenant,
        "currency": payload.currency,
        "total": total,
        "has_existing": existing is not None,
    }


def list_tenant_orders(db, tenant: str, limit: int = 10) -> dict:
    rows = db.query("orders").filter(tenant).order_by("created_at").limit(limit).all()
    return {"tenant": tenant, "count": len(rows), "limit": limit}


def calculate_discount(amount: int, is_vip: bool = False) -> int:
    if amount <= 0:
        return 0
    if is_vip and amount >= 100:
        return int(amount * 0.8)
    return amount


async def health_check(request) -> dict:
    return {"status": "ok", "method": request.method}
