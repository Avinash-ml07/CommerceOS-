from __future__ import annotations

import asyncio
import hashlib
import hmac
import time
from typing import Any

import razorpay

from audit_logger import AuditLogger
from config import Settings
from failure_handlers import retry_idempotent
from schemas import (
    PaymentLinkRequest,
    RazorpayOrderRequest,
    RazorpayOrderResponse,
    WebhookResult,
)


class RazorpayClient:
    def __init__(self, settings: Settings, audit: AuditLogger):
        self.settings = settings
        self.audit = audit
        self._client = None
        if not settings.dry_run:
            self._client = razorpay.Client(
                auth=(settings.razorpay_key_id, settings.razorpay_key_secret)
            )

    async def create_order(
        self,
        request: RazorpayOrderRequest,
        *,
        idempotency_key: str,
        request_id: str,
    ) -> RazorpayOrderResponse:
        if self.settings.dry_run:
            response = {
                "id": f"order_dry_{idempotency_key[:20]}",
                "entity": "order",
                "amount": request.amount,
                "amount_paid": 0,
                "amount_due": request.amount,
                "currency": request.currency,
                "receipt": request.receipt,
                "status": "created",
                "notes": request.notes,
            }
            self.audit.write(
                "razorpay_order_response",
                request_id,
                "DRY_RUN",
                "razorpay_client",
                {"response": response, "idempotency_key": idempotency_key},
            )
            return RazorpayOrderResponse(**response)

        async def call() -> RazorpayOrderResponse:
            # razorpay-python exposes order.create; execute it in a worker
            # so the FastAPI event loop is not blocked.
            payload = request.model_dump()
            payload["notes"] = {
                **payload.get("notes", {}),
                "agent_idempotency_key": idempotency_key,
            }
            self.audit.write(
                "razorpay_order_request",
                request_id,
                "API_CALL",
                "razorpay_client",
                {"payload": payload},
            )
            raw = await asyncio.to_thread(self._client.order.create, data=payload)
            self.audit.write(
                "razorpay_order_response",
                request_id,
                "API_RETURN",
                "razorpay_client",
                {"response": raw},
            )
            return RazorpayOrderResponse.model_validate(raw)

        return await retry_idempotent(
            call,
            retries=self.settings.max_retries,
            base_seconds=self.settings.retry_base_seconds,
            audit=self.audit,
            request_id=request_id,
        )

    async def create_payment_link(
        self,
        request: PaymentLinkRequest,
        *,
        idempotency_key: str,
        request_id: str,
    ) -> str:
        if self.settings.dry_run:
            link = f"{self.settings.public_base_url}/mock-pay/{idempotency_key[:24]}"
            self.audit.write(
                "payment_link_created",
                request_id,
                "DRY_RUN",
                "razorpay_client",
                {"link": link, "idempotency_key": idempotency_key},
            )
            return link

        async def call() -> str:
            payload: dict[str, Any] = {
                "amount": request.amount,
                "currency": request.currency,
                "reference_id": request.reference_id,
                "description": request.description,
                "reminder_enable": False,
            }
            if request.customer_name or request.customer_email or request.customer_contact:
                payload["customer"] = {
                    key: value
                    for key, value in {
                        "name": request.customer_name,
                        "email": request.customer_email,
                        "contact": request.customer_contact,
                    }.items()
                    if value
                }
            if request.expire_by:
                payload["expire_by"] = request.expire_by

            self.audit.write(
                "razorpay_payment_link_request",
                request_id,
                "API_CALL",
                "razorpay_client",
                {"payload": payload, "idempotency_key": idempotency_key},
            )
            raw = await asyncio.to_thread(
                self._client.payment_link.create, data=payload
            )
            self.audit.write(
                "razorpay_payment_link_response",
                request_id,
                "API_RETURN",
                "razorpay_client",
                {"response": raw},
            )
            return str(raw["short_url"])

        return await retry_idempotent(
            call,
            retries=self.settings.max_retries,
            base_seconds=self.settings.retry_base_seconds,
            audit=self.audit,
            request_id=request_id,
        )

    def verify_payment_signature(
        self,
        order_id: str,
        payment_id: str,
        signature: str,
    ) -> bool:
        if not self.settings.razorpay_key_secret:
            return False
        message = f"{order_id}|{payment_id}".encode()
        expected = hmac.new(
            self.settings.razorpay_key_secret.encode(),
            message,
            hashlib.sha256,
        ).hexdigest()
        return hmac.compare_digest(expected, signature)

    def verify_webhook_signature(self, body: bytes, signature: str) -> bool:
        if not self.settings.razorpay_webhook_secret:
            return False
        expected = hmac.new(
            self.settings.razorpay_webhook_secret.encode(),
            body,
            hashlib.sha256,
        ).hexdigest()
        return hmac.compare_digest(expected, signature)

    async def simulate_payment(self, order: RazorpayOrderResponse, success: bool) -> dict[str, Any]:
        """Local test-only simulation; it never calls a live payment API."""
        if not self.settings.dry_run:
            raise RuntimeError("Payment simulation is available only with DRY_RUN=true.")
        status = "paid" if success else "failed"
        response = {
            "order_id": order.id,
            "payment_id": f"pay_sim_{int(time.time() * 1000)}",
            "status": status,
            "amount": order.amount,
            "currency": order.currency,
        }
        return response

    def process_webhook(self, body: bytes, signature: str, event: str) -> WebhookResult:
        if not self.verify_webhook_signature(body, signature):
            return WebhookResult(
                accepted=False,
                event=event,
                reason="Invalid Razorpay webhook signature.",
            )
        return WebhookResult(
            accepted=True,
            event=event,
            reason="Webhook signature verified.",
        )
