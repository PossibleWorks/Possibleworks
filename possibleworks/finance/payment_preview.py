"""Dry run of a Payment Entry for the app's payment and receipt forms."""

import json

import erpnext
import frappe
from frappe import _
from frappe.utils import flt


def fill_converted_amount(pe):
	"""Between accounts in different currencies, convert a blank bank-side amount
	from the party side the way the desk form does: `received_amount` from
	`paid_amount` on a receipt or transfer, `paid_amount` from `received_amount`
	on a payment."""
	if pe.paid_from_account_currency == pe.paid_to_account_currency:
		return
	source, target = flt(pe.source_exchange_rate), flt(pe.target_exchange_rate)
	if not (source and target):
		return

	paid, received = flt(pe.paid_amount), flt(pe.received_amount)
	if pe.payment_type == "Pay":
		if received and not paid:
			pe.paid_amount = flt(received * target / source, pe.precision("paid_amount"))
	elif paid and not received:
		pe.received_amount = flt(paid * source / target, pe.precision("received_amount"))


@frappe.whitelist()
def preview_payment_entry(doc):
	"""Computes, without saving, what a save would set on a Payment Entry: the
	account currencies, both exchange rates (the posting date's rate when
	blank), the amounts in company currency, each reference's exchange rate and
	gain/loss, and the Exchange Gain/Loss deduction row.

	A blank bank-side amount is converted from the party side (see
	`fill_converted_amount`). Returns the computed document plus
	`company_currency`.
	"""
	if isinstance(doc, str):
		doc = json.loads(doc)

	doc = frappe._dict(doc)
	doc.doctype = "Payment Entry"

	is_saved = bool(doc.get("name") and frappe.db.exists("Payment Entry", doc.name))
	ptype = "write" if is_saved else "create"
	if not frappe.has_permission("Payment Entry", ptype):
		frappe.throw(_("Not permitted to {0} Payment Entry").format(ptype), frappe.PermissionError)

	# Recomputed below. A reference row that already carries a gain/loss is
	# skipped by set_missing_ref_details, so a stale one would stick.
	doc.deductions = [row for row in (doc.get("deductions") or []) if not row.get("is_exchange_gain_loss")]
	for row in doc.get("references") or []:
		row.pop("exchange_gain_loss", None)

	pe = frappe.get_doc(doc)
	# The form may send numbers as text.
	for field in ("paid_amount", "received_amount", "source_exchange_rate", "target_exchange_rate"):
		pe.set(field, flt(pe.get(field)) or None)

	# Same order as PaymentEntry.validate, without its checks and writes.
	pe.setup_party_account_field()
	pe.set_missing_values()
	pe.set_missing_ref_details(force=True)
	pe.set_exchange_rate()
	fill_converted_amount(pe)
	pe.set_amounts()
	pe.apply_taxes()
	pe.set_amounts_after_tax()

	result = pe.as_dict(convert_dates_to_str=True)
	result["company_currency"] = erpnext.get_company_currency(pe.company)
	# Not a stored field, so as_dict leaves it out.
	result["party_account_currency"] = pe.party_account_currency
	if not is_saved:
		result["name"] = None
	return result
