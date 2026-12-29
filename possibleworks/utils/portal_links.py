# Copyright (c) 2026, Possibleworks and contributors
# For license information, please see license.txt

"""Builds public portal links: {base}/{path}/{tenant}/{raw_token}."""

import frappe


def build_portal_url(
	base_url: str | None,
	path: str,
	company: str,
	raw_token: str,
	*,
	label: str = "Portal link",
	base_setting: str = "portal base URL",
) -> str | None:
	"""Returns None (after logging) when the Company has no tenant id or base_url is empty.
	label / base_setting only shape the log text so each caller's errors stay recognisable."""
	tenant_uuid = frappe.get_cached_value("Company", company, "custom_tenant_id")
	if not tenant_uuid:
		frappe.log_error(
			title=f"{label}: no custom_tenant_id on Company",
			message=f"Company {company} has no custom_tenant_id set - the link cannot be built.",
		)
		return None

	base = (base_url or "").rstrip("/")
	if not base:
		frappe.log_error(
			title=f"{label}: {base_setting} not configured",
			message=f"Possibleworks Settings has no {base_setting} set - the link cannot be built.",
		)
		return None

	return f"{base}/{path}/{tenant_uuid}/{raw_token}"
