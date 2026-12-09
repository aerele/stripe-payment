# Copyright (c) Frappe Technologies Pvt. Ltd. and contributors
# License: MIT. See LICENSE
#
# Unit tests for subscription helpers (mocked Stripe / DB).

from unittest import skipUnless
from unittest.mock import MagicMock, patch

import frappe
from frappe.tests import IntegrationTestCase
from payment_core.tests.gateway_account_utils import make_gateway_account

from stripe_payment.gateway.subscriptions import (
	find_erpnext_subscription,
	get_plan_payment_gateway,
	get_stripe_settings_for_gateway,
	get_subscription_line_items,
	link_stripe_subscription,
)

ERPNEXT_INSTALLED = "erpnext" in frappe.get_installed_apps()

if ERPNEXT_INSTALLED:
	from erpnext.tests.utils import BootStrapTestData


class TestStripeSubscriptions(IntegrationTestCase):
	def test_get_subscription_line_items_requires_synced_price(self):
		with (
			patch(
				"stripe_payment.gateway.subscriptions.get_subscription_plan_details",
				return_value=[frappe._dict(plan="PLAN-1", qty=2)],
			),
			patch(
				"stripe_payment.gateway.subscriptions.frappe.get_all",
				return_value=[["PLAN-1", None]],
			),
		):
			with self.assertRaises(frappe.ValidationError):
				get_subscription_line_items("Payment Request", "PR-1")

	def test_get_subscription_line_items_ok(self):
		with (
			patch(
				"stripe_payment.gateway.subscriptions.get_subscription_plan_details",
				return_value=[frappe._dict(plan="PLAN-1", qty=2)],
			),
			patch(
				"stripe_payment.gateway.subscriptions.frappe.get_all",
				return_value=[["PLAN-1", "price_123"]],
			),
		):
			items = get_subscription_line_items("Payment Request", "PR-1")
		self.assertEqual(items, [{"price": "price_123", "quantity": 2}])

	def test_find_erpnext_subscription_matches_plan_subset(self):
		with (
			patch("stripe_payment.gateway.subscriptions.frappe.db.exists", return_value=True),
			patch(
				"stripe_payment.gateway.subscriptions.frappe.get_all",
				side_effect=[
					["SUB-1"],  # candidates
					["PLAN-1", "PLAN-2"],  # plans on SUB-1
				],
			),
		):
			name = find_erpnext_subscription("CUST-1", ["PLAN-1"])
		self.assertEqual(name, "SUB-1")

	def test_link_stripe_subscription_sets_fields_when_present(self):
		with (
			patch("stripe_payment.gateway.subscriptions.frappe.db.has_column", return_value=True),
			patch("stripe_payment.gateway.subscriptions.frappe.db.set_value") as set_value,
		):
			link_stripe_subscription("SUB-1", "sub_abc", "cus_xyz")
		set_value.assert_called_once()
		args = set_value.call_args[0]
		self.assertEqual(args[0], "Subscription")
		self.assertEqual(args[1], "SUB-1")
		self.assertEqual(args[2]["stripe_subscription_id"], "sub_abc")
		self.assertEqual(args[2]["stripe_customer_id"], "cus_xyz")

	def test_get_payment_url_always_uses_hosted_checkout(self):
		from stripe_payment.gateway.checkout import get_payment_url

		settings = MagicMock()
		settings.name = "GW"

		with patch(
			"stripe_payment.gateway.checkout.create_checkout_session",
			return_value="https://checkout.stripe.com/pay",
		) as create:
			url = get_payment_url(settings, reference_doctype="Payment Request", reference_docname="PR-1")
		self.assertEqual(url, "https://checkout.stripe.com/pay")
		create.assert_called_once()


@skipUnless(ERPNEXT_INSTALLED, "Subscription Plan and gateway accounts ship with ERPNext")
class TestPlanPaymentGateway(IntegrationTestCase):
	"""A Subscription Plan's `payment_gateway` holds the Payment Gateway on ERPNext
	develop and a Payment Gateway Account row on version-16."""

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		# a new CI site has no company to hold the gateway account
		if not frappe.db.get_value("Company", {}):
			BootStrapTestData()
		cls.company = frappe.db.get_value("Company", {}, "name")
		abbr = frappe.db.get_value("Company", cls.company, "abbr")
		cls.cash = f"Cash - {abbr}"

	def _gateway(self):
		gateway = f"_Test Stripe Plan {frappe.generate_hash(length=6)}"
		frappe.get_doc({"doctype": "Payment Gateway", "gateway": gateway}).insert()
		account_row = make_gateway_account(gateway, self.company, self.cash)
		# set after the account: saving the gateway would validate this dynamic link,
		# and no real Stripe Settings is needed
		frappe.db.set_value(
			"Payment Gateway",
			gateway,
			{"gateway_settings": "Stripe Settings", "gateway_controller": "_Test Stripe Account"},
		)
		return gateway, account_row

	def test_plan_gateway_resolves_on_either_layout(self):
		gateway, account_row = self._gateway()
		self.assertEqual(get_plan_payment_gateway(gateway), gateway)
		self.assertEqual(get_plan_payment_gateway(account_row), gateway)
		self.assertIsNone(get_plan_payment_gateway("_Test missing account"))
		self.assertIsNone(get_plan_payment_gateway(None))

	def test_stripe_settings_found_for_the_plan_gateway(self):
		gateway, _account_row = self._gateway()
		with patch("stripe_payment.gateway.subscriptions.frappe.get_doc", return_value="settings") as get_doc:
			self.assertEqual(get_stripe_settings_for_gateway(gateway), "settings")
		get_doc.assert_called_once_with("Stripe Settings", "_Test Stripe Account")
