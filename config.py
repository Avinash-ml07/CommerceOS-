from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache


def _bool(name: str, default: bool) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _int(name: str, default: int) -> int:
    value = os.getenv(name)
    return int(value) if value is not None else default


def _float(name: str, default: float) -> float:
    value = os.getenv(name)
    return float(value) if value is not None else default


@dataclass(frozen=True)
class Settings:
    app_name: str
    environment: str
    host: str
    port: int
    openai_api_key: str
    openai_model: str
    razorpay_key_id: str
    razorpay_key_secret: str
    razorpay_webhook_secret: str
    razorpay_test_mode: bool
    dry_run: bool
    max_checkout_inr: int
    max_discount_percent: float
    max_items_per_line: int
    max_cart_lines: int
    max_price_drift_percent: float
    max_retries: int
    retry_base_seconds: float
    audit_path: str
    idempotency_db: str
    catalog_version: str
    public_base_url: str


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings(
        app_name=os.getenv("APP_NAME", "Razorpay Agentic Commerce Gateway"),
        environment=os.getenv("ENVIRONMENT", "development"),
        host=os.getenv("HOST", "127.0.0.1"),
        port=_int("PORT", 8000),
        openai_api_key=os.getenv("OPENAI_API_KEY", ""),
        openai_model=os.getenv("OPENAI_MODEL", "gpt-5"),
        razorpay_key_id=os.getenv("RAZORPAY_KEY_ID", ""),
        razorpay_key_secret=os.getenv("RAZORPAY_KEY_SECRET", ""),
        razorpay_webhook_secret=os.getenv("RAZORPAY_WEBHOOK_SECRET", ""),
        razorpay_test_mode=_bool("RAZORPAY_TEST_MODE", True),
        dry_run=_bool("DRY_RUN", False),
        max_checkout_inr=_int("MAX_CHECKOUT_INR", 100_000),
        max_discount_percent=_float("MAX_DISCOUNT_PERCENT", 15.0),
        max_items_per_line=_int("MAX_ITEMS_PER_LINE", 10),
        max_cart_lines=_int("MAX_CART_LINES", 20),
        max_price_drift_percent=_float("MAX_PRICE_DRIFT_PERCENT", 0.0),
        max_retries=_int("MAX_RETRIES", 3),
        retry_base_seconds=_float("RETRY_BASE_SECONDS", 0.5),
        audit_path=os.getenv("AUDIT_PATH", "./data/audit.jsonl"),
        idempotency_db=os.getenv("IDEMPOTENCY_DB", "./data/idempotency.sqlite3"),
        catalog_version=os.getenv("CATALOG_VERSION", "2026.08.30"),
        public_base_url=os.getenv("PUBLIC_BASE_URL", "http://127.0.0.1:8000"),
    )


def validate_runtime_configuration() -> None:
    s = get_settings()
    if not s.razorpay_test_mode:
        raise RuntimeError("This submission is intentionally locked to Razorpay Test Mode.")
    if s.max_checkout_inr <= 0:
        raise RuntimeError("MAX_CHECKOUT_INR must be positive.")
    if not 0 <= s.max_discount_percent <= 100:
        raise RuntimeError("MAX_DISCOUNT_PERCENT must be between 0 and 100.")
    if s.max_items_per_line < 1 or s.max_cart_lines < 1:
        raise RuntimeError("Cart limits must be positive.")
    if not s.dry_run and (not s.razorpay_key_id or not s.razorpay_key_secret):
        raise RuntimeError(
            "RAZORPAY_KEY_ID and RAZORPAY_KEY_SECRET are required unless DRY_RUN=true."
        )
