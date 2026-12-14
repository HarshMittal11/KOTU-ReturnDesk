"""Application settings, read once from environment variables.

Every variable is listed in .env.example. Defaults are safe for local development;
docker-compose.yml supplies the values used in the one-command start.
"""
from __future__ import annotations

import logging
import os
import secrets

log = logging.getLogger("returndesk.config")


def _bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def _float(name: str, default: float) -> float:
    raw = os.getenv(name)
    try:
        return float(raw) if raw not in (None, "") else default
    except ValueError:
        log.warning("Invalid %s=%r, using default %s", name, raw, default)
        return default


class Settings:
    def __init__(self) -> None:
        self.app_env: str = os.getenv("APP_ENV", "development").strip().lower()
        self.database_url: str = os.getenv(
            "DATABASE_URL", "postgresql://returndesk:returndesk@localhost:5432/returndesk"
        )

        # Security
        self.shopify_webhook_secret: str = os.getenv("SHOPIFY_WEBHOOK_SECRET", "")
        jwt_secret = os.getenv("JWT_SECRET", "").strip()
        if not jwt_secret:
            # No secret configured: generate one per process. Tokens stop working after a
            # restart, which is acceptable for local runs and never weaker than a default.
            jwt_secret = secrets.token_urlsafe(48)
            log.warning("JWT_SECRET is not set; generated an ephemeral signing key.")
        self.jwt_secret: str = jwt_secret
        self.token_ttl_hours: float = _float("TOKEN_TTL_HOURS", 12)
        self.cors_origins: list[str] = [
            o.strip()
            for o in os.getenv("CORS_ORIGINS", "http://localhost:3000,http://127.0.0.1:3000").split(",")
            if o.strip()
        ]

        # External services
        self.courier_ithink_url: str = os.getenv("COURIER_ITHINK_URL", "http://localhost:9100/ithink").rstrip("/")
        self.courier_shipdelight_url: str = os.getenv(
            "COURIER_SHIPDELIGHT_URL", "http://localhost:9100/shipdelight"
        ).rstrip("/")
        self.razorpay_api_url: str = os.getenv("RAZORPAY_API_URL", "http://localhost:9100/razorpay").rstrip("/")
        self.razorpay_key_id: str = os.getenv("RAZORPAY_KEY_ID", "")
        self.razorpay_key_secret: str = os.getenv("RAZORPAY_KEY_SECRET", "")

        # Tunables
        self.courier_timeout_seconds: float = _float("COURIER_TIMEOUT_SECONDS", 2.0)
        self.razorpay_timeout_seconds: float = _float("RAZORPAY_TIMEOUT_SECONDS", 10.0)
        self.warehouse_pincode: str = os.getenv("WAREHOUSE_PINCODE", "121001").strip()
        self.seed_demo_data: bool = _bool("SEED_DEMO_DATA", True)
        self.log_level: str = os.getenv("LOG_LEVEL", "INFO").upper()

    @property
    def is_test(self) -> bool:
        return self.app_env == "test"


settings = Settings()

