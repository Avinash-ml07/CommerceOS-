from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


class CatalogItem(BaseModel):
    model_config = ConfigDict(frozen=True)

    sku: str = Field(min_length=1, max_length=64, pattern=r"^[A-Z0-9_-]+$")
    name: str = Field(min_length=1, max_length=200)
    description: str = Field(min_length=1, max_length=1000)
    price_inr: int = Field(gt=0, le=10_000_000)
    stock: int = Field(ge=0, le=1_000_000)
    category: str = Field(min_length=1, max_length=100)
    complementary_skus: tuple[str, ...] = ()


class CatalogResponse(BaseModel):
    context: str = "https://schema.org"
    type: str = "ItemList"
    catalog_version: str
    currency: Literal["INR"] = "INR"
    items: list[dict[str, Any]]


class CartLine(BaseModel):
    sku: str = Field(min_length=1, max_length=64)
    quantity: int = Field(ge=1, le=100)


class Cart(BaseModel):
    lines: list[CartLine] = Field(min_length=1, max_length=20)


class DiscountProposal(BaseModel):
    code: str = Field(min_length=4, max_length=40, pattern=r"^[A-Z0-9_-]+$")
    percent: float = Field(ge=0, le=100)
    reason: str = Field(min_length=1, max_length=300)
    max_savings_inr: int = Field(ge=0)


class UpsellProposal(BaseModel):
    sku: str
    reason: str = Field(min_length=1, max_length=300)
    score: float = Field(ge=0, le=1)


class IntentAction(str, Enum):
    DISCOVER = "discover"
    CART = "cart"
    CHECKOUT = "checkout"
    PAY = "pay"
    DECLINE = "decline"


class AgentIntent(BaseModel):
    action: IntentAction
    cart: Cart | None = None
    requested_discount_percent: float = Field(default=0, ge=0, le=100)
    requested_discount_code: str | None = None
    upsell_skus: list[str] = Field(default_factory=list, max_length=10)
    payment_requested: bool = False
    rationale: str = Field(min_length=1, max_length=1000)
    customer_message: str = Field(min_length=1, max_length=2000)

    @field_validator("requested_discount_code")
    @classmethod
    def normalize_code(cls, value: str | None) -> str | None:
        return value.upper() if value else value


class GateDecision(BaseModel):
    allowed: bool
    decision_id: str
    reason_codes: list[str]
    reasons: list[str]
    canonical_cart: Cart | None = None
    subtotal_inr: int = 0
    discount_inr: int = 0
    total_inr: int = 0
    deterministic_discount_code: str | None = None
    policy_version: str


class RazorpayOrderRequest(BaseModel):
    amount: int = Field(gt=0)
    currency: Literal["INR"] = "INR"
    receipt: str = Field(min_length=1, max_length=40)
    notes: dict[str, str] = Field(default_factory=dict, max_length=15)


class RazorpayOrderResponse(BaseModel):
    id: str
    entity: str
    amount: int
    amount_paid: int = 0
    amount_due: int
    currency: str
    receipt: str | None = None
    status: str
    notes: dict[str, Any] = Field(default_factory=dict)


class PaymentLinkRequest(BaseModel):
    amount: int = Field(gt=0)
    currency: Literal["INR"] = "INR"
    reference_id: str = Field(min_length=1, max_length=40)
    description: str = Field(min_length=1, max_length=2048)
    customer_name: str | None = Field(default=None, max_length=200)
    customer_email: str | None = Field(default=None, max_length=320)
    customer_contact: str | None = Field(default=None, max_length=30)
    expire_by: int | None = Field(default=None, gt=0)


class AuditEntry(BaseModel):
    sequence: int = Field(ge=1)
    timestamp: datetime = Field(default_factory=now_utc)
    event: str
    request_id: str
    state: str
    actor: str
    payload: dict[str, Any] = Field(default_factory=dict)
    previous_hash: str
    entry_hash: str


class CheckoutRequest(BaseModel):
    session_id: str = Field(min_length=8, max_length=100)
    message: str = Field(min_length=1, max_length=5000)
    expected_catalog_version: str | None = None


class CheckoutResponse(BaseModel):
    session_id: str
    decision: GateDecision
    order: RazorpayOrderResponse | None = None
    payment_link: str | None = None


class SimulatedPaymentRequest(BaseModel):
    order_id: str = Field(min_length=1)
    success: bool = True


class WebhookResult(BaseModel):
    accepted: bool
    event: str
    reason: str


def default_catalog() -> tuple[CatalogItem, ...]:
    return (
        CatalogItem(
            sku="AI-STARTER",
            name="AI Starter Kit",
            description="Developer starter bundle for agentic commerce experiments.",
            price_inr=2499,
            stock=100,
            category="developer",
            complementary_skus=("API-BOOST", "SECURE-LOG"),
        ),
        CatalogItem(
            sku="API-BOOST",
            name="API Boost Pack",
            description="Additional API usage pack for commerce integrations.",
            price_inr=999,
            stock=250,
            category="developer",
            complementary_skus=("AI-STARTER",),
        ),
        CatalogItem(
            sku="SECURE-LOG",
            name="Secure Audit Pack",
            description="Immutable audit and observability pack.",
            price_inr=1499,
            stock=80,
            category="security",
            complementary_skus=("AI-STARTER",),
        ),
        CatalogItem(
            sku="TEAM-PRO",
            name="Team Pro License",
            description="Team license for agentic commerce workflows.",
            price_inr=7999,
            stock=40,
            category="license",
            complementary_skus=("SECURE-LOG", "API-BOOST"),
        ),
    )
