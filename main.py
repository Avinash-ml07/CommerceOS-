from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from agent_brain import AgentBrain
from audit_logger import AuditLogger
from config import get_settings, validate_runtime_configuration
from failure_handlers import (
    NetworkDegradationError,
    PriceDriftError,
    PromptInjectionError,
    StockOutError,
)
from policy_gatekeeper import IdempotencyStore, PolicyGatekeeper
from razorpay_client import RazorpayClient
from schemas import (
    CatalogResponse,
    CheckoutRequest,
    CheckoutResponse,
    PaymentLinkRequest,
    RazorpayOrderRequest,
    SimulatedPaymentRequest,
    default_catalog,
)

settings = get_settings()
validate_runtime_configuration()

catalog = default_catalog()
audit = AuditLogger(settings.audit_path)
idempotency = IdempotencyStore(settings.idempotency_db)
brain = AgentBrain(settings, audit)
gatekeeper = PolicyGatekeeper(settings, audit, idempotency)
razorpay_client = RazorpayClient(settings, audit)

app = FastAPI(
    title=settings.app_name,
    version="1.0.0",
    description=(
        "Dual-layer AI commerce gateway: probabilistic agent reasoning "
        "followed by deterministic payment authorization."
    ),
)


def request_id() -> str:
    return str(uuid.uuid4())


def stable_key(session_id: str, message: str) -> str:
    return hashlib.sha256(f"{session_id}:{message}".encode()).hexdigest()


@app.get("/health")
async def health() -> dict[str, Any]:
    return {
        "status": "ok",
        "environment": settings.environment,
        "razorpay_test_mode": settings.razorpay_test_mode,
        "dry_run": settings.dry_run,
        "catalog_version": settings.catalog_version,
        "policy_version": gatekeeper.POLICY_VERSION,
    }


@app.get("/catalog", response_model=CatalogResponse)
async def catalog_endpoint() -> CatalogResponse:
    items = []
    for item in catalog:
        items.append(
            {
                "@type": "Product",
                "sku": item.sku,
                "name": item.name,
                "description": item.description,
                "offers": {
                    "@type": "Offer",
                    "priceCurrency": "INR",
                    "price": item.price_inr,
                    "availability": (
                        "https://schema.org/InStock"
                        if item.stock > 0
                        else "https://schema.org/OutOfStock"
                    ),
                },
                "inventoryLevel": item.stock,
                "category": item.category,
                "complementarySkus": list(item.complementary_skus),
            }
        )
    return CatalogResponse(catalog_version=settings.catalog_version, items=items)


@app.get("/.well-known/ai-commerce.json")
async def ai_commerce_manifest() -> dict[str, Any]:
    return {
        "protocol": "x402-compatible-test-gateway",
        "version": "1.0",
        "mode": "razorpay-test",
        "catalog": f"{settings.public_base_url}/catalog",
        "checkout": f"{settings.public_base_url}/checkout",
        "payment": {
            "currency": "INR",
            "maximum_amount": settings.max_checkout_inr,
            "maximum_discount_percent": settings.max_discount_percent,
            "human_authorization_required": True,
        },
        "safety": {
            "deterministic_gate": True,
            "prompt_injection_rejection": True,
            "idempotency": True,
            "audit_hash_chain": True,
        },
    }


@app.post("/checkout", response_model=CheckoutResponse)
async def checkout(body: CheckoutRequest) -> CheckoutResponse:
    rid = request_id()
    idem = stable_key(body.session_id, body.message)

    audit.write(
        "checkout_received",
        rid,
        "RECEIVED",
        "api",
        {
            "session_id": body.session_id,
            "message": body.message,
            "idempotency_key": idem,
        },
    )

    try:
        intent = brain.parse(body.message, catalog, request_id=rid)
        decision = gatekeeper.evaluate(
            intent,
            body.message,
            catalog,
            request_id=rid,
            idempotency_key=idem,
        )

        if not decision.allowed:
            return CheckoutResponse(session_id=body.session_id, decision=decision)

        # Critical pre-money revalidation.
        gatekeeper.verify_price_and_stock_before_payment(decision, catalog)

        receipt = f"rcpt_{idem[:30]}"
        order_request = RazorpayOrderRequest(
            amount=decision.total_inr * 100,
            currency="INR",
            receipt=receipt,
            notes={
                "agent_decision": decision.decision_id[:200],
                "policy_version": decision.policy_version,
                "catalog_version": settings.catalog_version,
                "discount_code": decision.deterministic_discount_code or "NONE",
            },
        )
        audit.write(
            "payment_authorization",
            rid,
            "AUTHORIZED_BY_GATE",
            "main",
            {
                "total_inr": decision.total_inr,
                "amount_subunits": order_request.amount,
                "decision_id": decision.decision_id,
            },
        )

        order = await razorpay_client.create_order(
            order_request,
            idempotency_key=idem,
            request_id=rid,
        )

        link_request = PaymentLinkRequest(
            amount=order.amount,
            currency="INR",
            reference_id=receipt,
            description=f"Agentic commerce checkout {decision.decision_id[:12]}",
            expire_by=int((datetime.now(timezone.utc) + timedelta(hours=1)).timestamp()),
        )
        link = await razorpay_client.create_payment_link(
            link_request,
            idempotency_key=idem,
            request_id=rid,
        )

        audit.write(
            "checkout_completed",
            rid,
            "AWAITING_PAYMENT",
            "main",
            {"order_id": order.id, "payment_link": link},
        )
        return CheckoutResponse(
            session_id=body.session_id,
            decision=decision,
            order=order,
            payment_link=link,
        )

    except PromptInjectionError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except (PriceDriftError, StockOutError) as exc:
        audit.exception(rid, "ABORTED", "main", exc)
        raise HTTPException(status_code=409, detail=str(exc))
    except NetworkDegradationError as exc:
        audit.exception(rid, "RETRY_EXHAUSTED", "main", exc)
        raise HTTPException(status_code=503, detail=str(exc))
    except Exception as exc:
        audit.exception(rid, "FAILED", "main", exc)
        raise HTTPException(status_code=500, detail="Checkout failed safely; no payment authorization was returned.")


@app.post("/simulate-payment")
async def simulate_payment(body: SimulatedPaymentRequest) -> dict[str, Any]:
    if not settings.dry_run:
        raise HTTPException(status_code=403, detail="Simulation requires DRY_RUN=true.")
    # The simulator accepts an order ID but does not infer amount from client input.
    # This endpoint is deliberately test-only.
    fake_order = {
        "id": body.order_id,
        "entity": "order",
        "amount": 0,
        "amount_due": 0,
        "amount_paid": 0,
        "currency": "INR",
        "status": "created",
    }
    from schemas import RazorpayOrderResponse
    result = await razorpay_client.simulate_payment(
        RazorpayOrderResponse(**fake_order),
        body.success,
    )
    audit.write("simulated_payment", body.order_id, result["status"].upper(), "test_simulator", result)
    return result


@app.post("/webhooks/razorpay")
async def razorpay_webhook(
    request: Request,
    x_razorpay_signature: str | None = Header(default=None),
) -> JSONResponse:
    body = await request.body()
    signature = x_razorpay_signature or ""
    try:
        event_payload = json.loads(body.decode("utf-8"))
        event = str(event_payload.get("event", "unknown"))
    except json.JSONDecodeError:
        event = "invalid_json"

    result = razorpay_client.process_webhook(body, signature, event)
    audit.write(
        "razorpay_webhook",
        request_id(),
        "ACCEPTED" if result.accepted else "REJECTED",
        "webhook",
        {"event": event, "reason": result.reason},
    )
    if not result.accepted:
        raise HTTPException(status_code=401, detail=result.reason)
    return JSONResponse(result.model_dump())


@app.exception_handler(Exception)
async def unexpected_error_handler(request: Request, exc: Exception):
    # Do not leak internal exception details through the HTTP boundary.
    rid = request_id()
    audit.exception(rid, "UNHANDLED", "fastapi", exc, {"path": request.url.path})
    return JSONResponse(
        status_code=500,
        content={
            "error": "internal_error",
            "request_id": rid,
            "message": "The request failed safely. No payment authorization was exposed.",
        },
    )


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host=settings.host, port=settings.port)
