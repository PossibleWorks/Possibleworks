# Copyright (c) 2026, Possibleworks and contributors
# For license information, please see license.txt

"""Maps a template or contract doc to the inputs of render.render (the only place that does).

Works on any doc with parties / roles / fields / field_access, so contracts reuse it.
"""

import frappe

from possibleworks.contracts.access import field_access_for
from possibleworks.contracts.render import render
from possibleworks.contracts.types import FieldAcc


def build_render_inputs(doc, *, as_role: str | None = None, values: dict | None = None) -> dict:
	"""Keyword arguments for render(); `values` defaults to empty (a template has none)."""
	return {
		"fields": {f.field_key: {"label": f.label, "fieldtype": f.fieldtype, "options": f.options} for f in doc.fields},
		"values": values or {},
		"parties": [{"referred_as": p.label} for p in doc.parties],
		"signers": [{"label": r.label} for r in sorted(doc.roles, key=lambda r: r.sign_order or 0) if r.is_signer],
		"access": field_access_for(doc, as_role),
		"logo_url": company_logo_url(),
	}


def render_visible(doc, access: dict[str, FieldAcc]) -> tuple[dict, str]:
	"""(values, html) for one viewer: only the fields `access` leaves visible, and the text rendered with just those."""
	values = {f.field_key: f.value for f in doc.fields if access.get(f.field_key, "hidden") != "hidden"}
	return values, render(doc.body_html, **{**build_render_inputs(doc, values=values), "access": access})


def company_logo_url() -> str | None:
	"""The default company's logo; render() drops anything that isn't a local file URL."""
	company = frappe.defaults.get_global_default("company")
	return frappe.db.get_value("Company", company, "company_logo") if company else None
