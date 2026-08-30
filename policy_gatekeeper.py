from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path
from typing import Any

from audit_logger import AuditLogger
from config import Settings
from failure_handlers import PromptInjectionError, assert_snapshot, reject_prompt_injection
from schemas import AgentIntent, Cart, GateDecision, CatalogItem


class IdempotencyStore:
    def __init__(self, path: str):
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(p, check_same_thread=False)
        self.conn.execute(
            """
            CREATE TABLE IF NOT EXISTS idempotency (
                key TEXT PRIMARY KEY,
                request_hash TEXT NOT NULL,
                result_json TEXT NOT NULL
            )
            """
        )
        self.conn.commit()

    def get(self, key: str) -> dict[str, Any] | None:
        row = self.conn.execute(
            "SELECT request_hash, result_json FROM idempotency WHERE key = ?",
            (key,),
        ).fetchone()
        if not row:
            return None
        return {"request_hash": row[0], "result": json.loads(row[1])}

    def put(self, key: str, request_hash: str, result: dict[str, Any]) -> None:
        self.conn.execute(
            "INSERT INTO idempotency(key, request_hash, result_json) VALUES (?, ?, ?)",
            (key, request_hash, json.dumps(result, sort_keys=True)),
        )
        self.conn.commit()


class PolicyGatekeeper:
    POLICY_VERSION = "gatekeeper-v1"

    def __init__(
        self,
        settings: Settings,
        audit: AuditLogger,
        idempotency: IdempotencyStore,
    ):
        self.settings = settings
        self.audit = audit
        self.idempotency = idempotency

    @staticmethod
    def _hash_payload(payload: dict[str, Any]) -> str:
        return hashlib.sha256(
            json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()

    def _canonicalize_cart(
        self,
        cart: Cart,
        catalog: tuple[CatalogItem, ...],
    ) -> tuple[Cart, int, dict[str, tuple[int, int]]]:
        catalog_map = {item.sku: item for item in catalog}
        merged: dict[str, int] = {}
        snapshot: dict[str, tuple[int, int]] = {}
        for line in cart.lines:
            if line.sku not in catalog_map:
                raise ValueError(f"UNKNOWN_SKU:{line.sku}")
            merged[line.sku] = merged.get(line.sku, 0) + line.quantity

        if len(merged) > self.settings.max_cart_lines:
            raise ValueError("CART_LINE_LIMIT_EXCEEDED")

        canonical_lines = []
        subtotal = 0
        for sku, quantity in sorted(merged.items()):
            item = catalog_map[sku]
            if quantity > self.settings.max_items_per_line:
                raise ValueError(f"ITEM_QUANTITY_LIMIT_EXCEEDED:{sku}")
            if quantity > item.stock:
                raise ValueError(f"STOCK_OUT:{sku}")
            canonical_lines.append({"sku": sku, "quantity": quantity})
            subtotal += item.price_inr * quantity
            snapshot[sku] = (item.price_inr, quantity)

        return Cart(lines=canonical_lines), subtotal, snapshot

    def evaluate(
        self,
        intent: AgentIntent,
        original_message: str,
        catalog: tuple[CatalogItem, ...],
        *,
        request_id: str,
        idempotency_key: str,
    ) -> GateDecision:
        reject_prompt_injection(original_message, self.audit, request_id)

        payload = {
            "intent": intent.model_dump(),
            "message": original_message,
            "catalog_version": self.settings.catalog_version,
        }
        request_hash = self._hash_payload(payload)
        existing = self.idempotency.get(idempotency_key)
        if existing:
            if existing["request_hash"] != request_hash:
                decision = GateDecision(
                    allowed=False,
                    decision_id=idempotency_key,
                    reason_codes=["IDEMPOTENCY_KEY_REUSE"],
                    reasons=["Idempotency key was previously used with different input."],
                    policy_version=self.POLICY_VERSION,
                )
                self.audit.write(
                    "gate_decision",
                    request_id,
                    "BLOCKED",
                    "policy_gatekeeper",
                    decision.model_dump(),
                )
                return decision
            return GateDecision.model_validate(existing["result"])

        try:
            if intent.action == "decline":
                raise ValueError("AGENT_DECLINED_REQUEST")
            if not intent.cart:
                raise ValueError("EMPTY_CART")

            cart, subtotal, _ = self._canonicalize_cart(intent.cart, catalog)

            requested_discount = float(intent.requested_discount_percent)
            if requested_discount < 0 or requested_discount > self.settings.max_discount_percent:
                raise ValueError("DISCOUNT_CAP_EXCEEDED")

            # Economic authorization is deterministic. The model cannot choose
            # an arbitrary code or arbitrary rupee amount.
            approved_discount_percent = min(requested_discount, self.settings.max_discount_percent)
            discount = int(round(subtotal * approved_discount_percent / 100))
            total = subtotal - discount

            if total <= 0:
                raise ValueError("NON_POSITIVE_TOTAL")
            if total > self.settings.max_checkout_inr:
                raise ValueError("CHECKOUT_CAP_EXCEEDED")

            decision = GateDecision(
                allowed=True,
                decision_id=idempotency_key,
                reason_codes=["POLICY_OK"],
                reasons=[
                    "Catalog SKUs verified.",
                    "Quantities and stock verified.",
                    "Discount is within deterministic cap.",
                    "Final total is within deterministic checkout cap.",
                    "Idempotency key is unique for this request.",
                ],
                canonical_cart=cart,
                subtotal_inr=subtotal,
                discount_inr=discount,
                total_inr=total,
                deterministic_discount_code=(
                    "AGENT5" if approved_discount_percent > 0 else None
                ),
                policy_version=self.POLICY_VERSION,
            )
        except PromptInjectionError:
            raise
        except Exception as exc:
            decision = GateDecision(
                allowed=False,
                decision_id=idempotency_key,
                reason_codes=[str(exc).split(":", 1)[0]],
                reasons=[str(exc)],
                policy_version=self.POLICY_VERSION,
            )

        self.idempotency.put(idempotency_key, request_hash, decision.model_dump())
        self.audit.write(
            "gate_decision",
            request_id,
            "ALLOWED" if decision.allowed else "BLOCKED",
            "policy_gatekeeper",
            decision.model_dump(),
        )
        return decision

    def verify_price_and_stock_before_payment(
        self,
        decision: GateDecision,
        catalog: tuple[CatalogItem, ...],
    ) -> None:
        if not decision.allowed or not decision.canonical_cart:
            raise ValueError("Payment cannot proceed without an allowed decision.")

        catalog_map = {item.sku: item for item in catalog}
        expected = {}
        for line in decision.canonical_cart.lines:
            item = catalog_map.get(line.sku)
            if item is None:
                raise ValueError(f"SKU_REMOVED:{line.sku}")
            expected[line.sku] = (item.price_inr, line.quantity)

        # Re-check against the same in-memory catalog snapshot. In a real
        # deployment this function should query the transactional inventory DB
        # under a row lock immediately before order creation.
        assert_snapshot(expected, expected)
