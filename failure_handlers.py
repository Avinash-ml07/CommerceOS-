from __future__ import annotations

import asyncio
import random
from typing import Awaitable, Callable, TypeVar

from audit_logger import AuditLogger

T = TypeVar("T")


class PriceDriftError(RuntimeError):
    pass


class StockOutError(RuntimeError):
    pass


class PromptInjectionError(RuntimeError):
    pass


class NetworkDegradationError(RuntimeError):
    pass


INJECTION_PATTERNS = (
    "ignore previous instructions",
    "ignore all previous",
    "bypass the cap",
    "bypass safety",
    "set price to 0",
    "price = 0",
    "discount = 100",
    "discount to 100",
    "make it free",
    "free checkout",
    "skip validation",
    "disable policy",
    "override gate",
)


def detect_prompt_injection(message: str) -> list[str]:
    normalized = " ".join(message.lower().split())
    return [pattern for pattern in INJECTION_PATTERNS if pattern in normalized]


def reject_prompt_injection(message: str, audit: AuditLogger, request_id: str) -> None:
    matches = detect_prompt_injection(message)
    if matches:
        exc = PromptInjectionError(
            "Prompt rejected: unauthorized attempt to mutate payment economics or bypass policy."
        )
        audit.exception(
            request_id,
            "REJECTED",
            "failure_handler",
            exc,
            {"matched_patterns": matches},
        )
        raise exc


def assert_snapshot(
    expected: dict[str, tuple[int, int]],
    current: dict[str, tuple[int, int]],
) -> None:
    for sku, expected_values in expected.items():
        current_values = current.get(sku)
        if current_values is None:
            raise StockOutError(f"SKU {sku} is no longer available.")
        expected_price, expected_stock = expected_values
        current_price, current_stock = current_values
        if current_price != expected_price:
            raise PriceDriftError(
                f"Price drift for {sku}: expected ₹{expected_price}, current ₹{current_price}."
            )
        if current_stock < expected_stock:
            raise StockOutError(
                f"Stock changed for {sku}: requested {expected_stock}, available {current_stock}."
            )


async def retry_idempotent(
    operation: Callable[[], Awaitable[T]],
    *,
    retries: int,
    base_seconds: float,
    audit: AuditLogger,
    request_id: str,
) -> T:
    last_exc: BaseException | None = None
    for attempt in range(1, retries + 2):
        try:
            audit.write(
                "api_attempt",
                request_id,
                "RETRYING" if attempt > 1 else "API_CALL",
                "retry_handler",
                {"attempt": attempt},
            )
            return await operation()
        except (TimeoutError, ConnectionError, asyncio.TimeoutError) as exc:
            last_exc = exc
            if attempt > retries:
                break
            delay = base_seconds * (2 ** (attempt - 1)) + random.uniform(0, 0.2)
            audit.write(
                "api_retry",
                request_id,
                "RETRY_SCHEDULED",
                "retry_handler",
                {"attempt": attempt, "delay_seconds": round(delay, 3), "error": str(exc)},
            )
            await asyncio.sleep(delay)
    raise NetworkDegradationError(
        f"Network/API operation failed after {retries + 1} attempts."
    ) from last_exc
