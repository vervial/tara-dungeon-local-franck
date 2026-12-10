"""Read OpenRouter billing fields for the local dashboard."""

from decimal import Decimal
from threading import Thread
from time import monotonic

import httpx2

CREDITS_URL = "https://openrouter.ai/api/v1/credits"
BALANCE_REFRESH_SECONDS = 60


def credit_amount(value: object) -> Decimal | None:
    if type(value) not in (int, float):
        return None
    amount = Decimal(str(value))
    return amount if amount.is_finite() and amount >= 0 else None


def response_cost(response: dict) -> Decimal | None:
    details = response.get("provider_details") or {}
    if isinstance(details, dict):
        if (cost := credit_amount(details.get("cost"))) is not None:
            return cost
    # The installed SDK omits zero-valued costs from provider_details.
    model = response.get("model_name")
    if isinstance(model, str) and model.endswith(":free"):
        return Decimal(0)
    return None


def fetch_balance(key: str) -> Decimal:
    response = httpx2.get(
        CREDITS_URL,
        headers={"Authorization": f"Bearer {key}"},
        timeout=4,
        follow_redirects=False,
    )
    response.raise_for_status()
    data = response.json()["data"]
    purchased = credit_amount(data["total_credits"])
    used = credit_amount(data["total_usage"])
    if purchased is None or used is None:
        raise ValueError("OpenRouter returned invalid credit totals")
    return purchased - used


class CreditBalance:
    """Refresh the account balance off the monitor's request thread."""

    def __init__(self, key: str | None):
        self.key = key
        self.next_check = 0.0
        self.snapshot = {"remaining": None, "status": "loading" if key else "unconfigured"}
        self.worker: Thread | None = None

    def read(self):
        now = monotonic()
        if self.key and now >= self.next_check and not (self.worker and self.worker.is_alive()):
            self.next_check = now + BALANCE_REFRESH_SECONDS
            self.worker = Thread(target=self.refresh, args=(self.key,), daemon=True)
            self.worker.start()
        return self.snapshot

    def refresh(self, key: str):
        try:
            value = fetch_balance(key)
        except (httpx2.HTTPError, KeyError, ValueError, TypeError):
            remaining = self.snapshot["remaining"]
            self.snapshot = {
                "remaining": remaining,
                "status": "stale" if remaining is not None else "unavailable",
            }
        else:
            self.snapshot = {"remaining": float(value), "status": "current"}
