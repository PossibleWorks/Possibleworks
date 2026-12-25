# Copyright (c) 2026, Possibleworks and contributors
# For license information, please see license.txt

import frappe

DOCTYPE = "Possibleworks Settings"


def get_settings() -> frappe._dict:
	"""Contracts switches from Possibleworks Settings. portal_base_url is the bare
	origin (no trailing slash): the contract-specific URL, else the RFQ portal one."""
	s = frappe.get_cached_doc(DOCTYPE)
	url = (s.contract_sign_portal_base_url or s.guest_quotation_portal_base_url or "").rstrip("/")
	return frappe._dict(
		enabled=bool(s.enable_contracts),
		block_signee_edits=bool(s.contracts_block_signee_edits),
		portal_base_url=url or None,
	)


def require_enabled():
	if not get_settings().enabled:
		frappe.throw("Contracts is not enabled for this company", frappe.ValidationError)
