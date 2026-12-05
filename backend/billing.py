"""Stripe Checkout for the Render staging application."""
from __future__ import annotations

import hashlib
import json
import os
from urllib.error import URLError
from urllib.parse import urlencode, urlparse
from urllib.request import Request, urlopen

PLANS = {
    "monthly": ("STRIPE_MONTHLY_PRICE_ID", 999, "month"),
    "annual": ("STRIPE_ANNUAL_PRICE_ID", 9900, "year"),
}


class BillingError(Exception):
    def __init__(self, message="Membership billing is temporarily unavailable.", status=503):
        super().__init__(message)
        self.status = status


class Billing:
    def __init__(self, store):
        self.store = store
        self.key = os.getenv("STRIPE_SECRET_KEY", "").strip()
        self.prices = {plan: os.getenv(spec[0], "").strip() for plan, spec in PLANS.items()}
        self.base_url = (os.getenv("BILLING_RETURN_URL") or os.getenv("RENDER_EXTERNAL_URL", "")).rstrip("/")

    @property
    def configured(self):
        url = urlparse(self.base_url)
        return (
            self.key.startswith(("sk_test_", "rk_test_"))
            and all(price.startswith("price_") for price in self.prices.values())
            and url.scheme == "https" and bool(url.hostname)
        )

    def _stripe(self, method, endpoint, fields=None, key=None):
        if not self.configured:
            raise BillingError()
        params = urlencode(fields or {})
        url = f"https://api.stripe.com/v1/{endpoint}"
        headers = {"Authorization": f"Bearer {self.key}", "Stripe-Version": "2025-06-30.basil"}
        if key:
            headers["Idempotency-Key"] = key
        if method == "GET" and params:
            url += "?" + params
        body = params.encode() if method == "POST" else None
        if body is not None:
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        try:
            with urlopen(Request(url, data=body, headers=headers, method=method), timeout=8) as response:
                return json.load(response)
        except (URLError, TimeoutError, ValueError) as exc:
            raise BillingError() from exc

    def _subscriptions(self, customer):
        params = {"customer": customer, "status": "all", "limit": 100}
        while True:
            page = self._stripe("GET", "subscriptions", params)
            for subscription in page["data"]:
                params["starting_after"] = subscription["id"]
                if subscription["status"] in {"canceled", "incomplete_expired"}:
                    continue
                if any(item["price"]["id"] in self.prices.values() for item in subscription["items"]["data"]):
                    yield subscription
            if not page["has_more"]:
                return

    def status(self, member_id):
        if not self.configured:
            return {"configured": False, "active": False, "can_manage": False}
        customer = self.store.billing_customer(member_id)
        subscriptions = list(self._subscriptions(customer)) if customer else []
        return {
            "configured": True,
            "active": any(item["status"] in {"active", "trialing"} for item in subscriptions),
            "can_manage": bool(subscriptions),
        }

    def checkout(self, member_id, plan):
        if not isinstance(plan, str) or plan not in PLANS:
            raise BillingError("Choose monthly or annual membership.", 400)
        price_id = self.prices[plan]
        price = self._stripe("GET", f"prices/{price_id}")
        _, amount, interval = PLANS[plan]
        recurring = price.get("recurring") or {}
        if not (
            price["active"] and price["currency"] == "gbp" and price["unit_amount"] == amount
            and recurring.get("interval") == interval and recurring.get("interval_count") == 1
        ):
            raise BillingError()
        with self.store.billing_lock(member_id) as claimed:
            if not claimed:
                raise BillingError("Checkout is already opening. Please try again in a moment.", 409)
            customer = self.store.billing_customer(member_id)
            if not customer:
                customer = self._stripe("POST", "customers", key=f"act-staging-customer-{member_id}")["id"]
                self.store.set_billing_customer(member_id, customer)
            sessions = self._stripe("GET", "checkout/sessions", {"customer": customer, "limit": 1})["data"]
            latest = sessions[0] if sessions else {}
            open_checkout = latest.get("status") == "open"
            if open_checkout and latest.get("metadata", {}).get("act_price") != price_id:
                self._stripe("POST", f"checkout/sessions/{latest['id']}/expire")
                open_checkout = False
            if next(self._subscriptions(customer), None):
                raise BillingError("Please manage your existing subscription through the billing portal.", 409)
            if open_checkout:
                return latest["url"]
            anchor = hashlib.sha256(f"{customer}:{latest.get('id')}:{price_id}".encode()).hexdigest()
            session = self._stripe("POST", "checkout/sessions", {
                "mode": "subscription",
                "customer": customer,
                "line_items[0][price]": price_id,
                "line_items[0][quantity]": 1,
                "payment_method_types[0]": "card",
                "allow_promotion_codes": "true",
                "payment_method_collection": "if_required",
                "metadata[act_price]": price_id,
                "success_url": self.base_url + "/?checkout=complete",
                "cancel_url": self.base_url + "/?checkout=cancelled",
            }, key=f"act-staging-checkout-{anchor}")
            return session["url"]

    def portal(self, member_id):
        customer = self.store.billing_customer(member_id)
        if not customer:
            raise BillingError("There is no subscription to manage yet.", 404)
        return self._stripe("POST", "billing_portal/sessions", {
            "customer": customer, "return_url": self.base_url + "/?checkout=portal",
        })["url"]
