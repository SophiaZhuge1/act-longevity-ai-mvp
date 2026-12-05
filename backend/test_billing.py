from contextlib import nullcontext
from unittest import TestCase
from unittest.mock import Mock, patch

import app
from billing import Billing, BillingError


class BillingTests(TestCase):
    def setUp(self):
        self.store = Mock()
        self.store.billing_customer.return_value = "cus_test"
        self.store.billing_lock.return_value = nullcontext(True)
        with patch.dict("os.environ", {
            "STRIPE_SECRET_KEY": "sk_test_fixture",
            "STRIPE_MONTHLY_PRICE_ID": "price_monthly",
            "STRIPE_ANNUAL_PRICE_ID": "price_annual",
            "BILLING_RETURN_URL": "https://example.onrender.com",
        }):
            self.billing = Billing(self.store)

    def test_checkout_uses_exact_annual_price_and_stripe_promotion_codes(self):
        self.billing._stripe = Mock(side_effect=[
            {"active": True, "currency": "gbp", "unit_amount": 9900,
             "recurring": {"interval": "year", "interval_count": 1}},
            {"data": []},
            {"data": [], "has_more": False},
            {"url": "https://checkout.stripe.com/test"},
        ])
        self.assertEqual(self.billing.checkout("member", "annual"), "https://checkout.stripe.com/test")
        method, endpoint, form = self.billing._stripe.call_args.args
        self.assertEqual((method, endpoint), ("POST", "checkout/sessions"))
        self.assertEqual(form["line_items[0][price]"], "price_annual")
        self.assertEqual(form["allow_promotion_codes"], "true")
        self.assertEqual(form["payment_method_collection"], "if_required")
        self.assertIn("checkout=complete", form["success_url"])
        self.assertNotIn("member", form["success_url"])

    def test_wrong_amount_is_rejected_before_checkout(self):
        self.billing._stripe = Mock(return_value={
            "active": True, "currency": "gbp", "unit_amount": 9900,
            "recurring": {"interval": "month", "interval_count": 1},
        })
        with self.assertRaises(BillingError):
            self.billing.checkout("member", "monthly")
        self.store.billing_lock.assert_not_called()

    def test_access_changes_with_stripe_subscription_state(self):
        def page(status, price):
            return {"has_more": False, "data": [{
                "id": "sub_test", "status": status, "items": {"data": [{"price": {"id": price}}]},
            }]}
        self.billing._stripe = Mock(side_effect=[
            page("active", "price_unrelated"),
            page("active", "price_monthly"),
            page("past_due", "price_monthly"),
            page("canceled", "price_monthly"),
        ])
        self.assertFalse(self.billing.status("member")["active"])
        self.assertTrue(self.billing.status("member")["active"])
        self.assertEqual(self.billing.status("member"), {"configured": True, "active": False, "can_manage": True})
        self.assertFalse(self.billing.status("member")["can_manage"])

    def test_live_key_is_disabled_on_staging(self):
        self.billing.key = "sk_live_fixture"
        self.assertFalse(self.billing.configured)


class ReportMembershipTests(TestCase):
    def setUp(self):
        self.record = {
            "user_id": "U-test", "member_id": "M-test", "profile": {},
            "scores": {"wellbeing": 70}, "recommendations": [{"body": "private recommendation"}],
            "persona": "private plan", "chat_token_hash": "hidden", "videos": [],
        }
        self.handler = app.Handler.__new__(app.Handler)
        self.handler._send = Mock()

    def test_free_report_omits_recommendations_and_secret_hashes(self):
        with patch.object(app.store, "authorised_report", return_value=self.record), \
                patch.object(app.store, "member_history", return_value=[]):
            self.handler._report_or_billing("/api/report", {"user_id": "U-test", "chat_token": "token"})
        returned = self.handler._send.call_args.args[0]
        self.assertEqual(returned["scores"], self.record["scores"])
        self.assertNotIn("recommendations", returned)
        self.assertNotIn("chat_token_hash", returned)
        self.assertNotIn("private plan", returned["persona"])

    def test_free_member_cannot_call_chat_or_read_paid_recommendations(self):
        self.handler._read_json = Mock(return_value={
            "user_id": "U-test", "message": "What can I do?", "ai_consent": True, "chat_token": "token",
        })
        with patch.object(app.store, "authorised_report", return_value=self.record), \
                patch.object(app.billing, "status", return_value={"configured": True, "active": False}), \
                patch.object(app, "answer_question") as ai:
            self.handler.path = "/api/chat"
            self.handler.do_POST()
            self.assertEqual(self.handler._send.call_args.kwargs["status"], 402)
            ai.assert_not_called()
            self.handler._report_or_billing("/api/billing/status", self.handler._read_json())
            self.assertNotIn("premium", self.handler._send.call_args.args[0])

    def test_billing_endpoints_require_the_private_report_token(self):
        with patch.object(app.store, "authorised_report", return_value=None), \
                patch.object(app.billing, "checkout") as checkout:
            self.handler._report_or_billing("/api/billing/checkout", {"user_id": "U-test", "plan": "annual"})
        self.assertEqual(self.handler._send.call_args.kwargs["status"], 403)
        checkout.assert_not_called()
