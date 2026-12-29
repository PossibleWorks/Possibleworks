# Copyright (c) 2026, Possibleworks and contributors
# For license information, please see license.txt

"""Maps a template or contract doc to the inputs of render.render (the only place that does).

Works on any doc with parties / roles / fields / field_access, so contracts reuse it.
"""

import frappe
from frappe.utils import cint, get_fullname

from possibleworks.contracts.access import EDITABLE_STATUSES, field_access_for
from possibleworks.contracts.render import render, with_agreement_blocks
from possibleworks.contracts.types import PARTY_KEYS, FieldAcc


def printed_body(doc) -> str | None:
	"""The body to print. Until sending (which stores it), missing parties and signatures blocks are filled in here; a
	contract already sent prints exactly what it was sent with, so its content hash holds. An uploaded PDF has no body."""
	if doc.get("source_pdf") or (doc.get("status") or "Draft") not in EDITABLE_STATUSES:
		return doc.body_html
	return with_agreement_blocks(doc.body_html)


def build_render_inputs(doc, *, as_role: str | None = None, values: dict | None = None, signed: bool = False) -> dict:
	"""Keyword arguments for render(); `values` defaults to empty (a template has none). `signed` fills the signature
	block with who signed, when and how (what people see); otherwise it shows the signing roles only."""
	return {
		"fields": {f.field_key: {"label": f.label, "fieldtype": f.fieldtype, "options": f.options} for f in doc.fields},
		"values": values or {},
		# A template's parties have a label only; a contract's also carry their details.
		"parties": [{**{k: p.get(k) for k in PARTY_KEYS}, "referred_as": p.get("referred_as") or p.label} for p in doc.parties],
		"signers": signer_details(doc) if signed else
			[{"label": r.label, "on_behalf_of": party_name(doc, r.party_key), "method": r.signature_method or "Click"}
			for r in sorted(doc.roles, key=lambda r: r.sign_order or 0) if r.is_signer],
		"access": field_access_for(doc, as_role),
		"logo_url": company_logo_url(),
	}


def party_name(doc, party_key: str | None) -> str | None:
	party = next((p for p in doc.parties if p.party_key == party_key), None)
	return party and (party.get("legal_name") or party.label)


def signer_details(doc) -> list[dict]:
	"""A contract's signers in signing order, as the signature block shows them."""
	roles = {r.role_key: r for r in doc.roles}
	role = lambda p: roles.get(p.role_key) or frappe._dict()
	return [{
		"label": role(p).label or "", "on_behalf_of": party_name(doc, p.party_key or role(p).party_key),
		"email": p.email or (p.user and frappe.db.get_value("User", p.user, "email")), "full_name": p.full_name or (p.user and get_fullname(p.user)),
		"status": p.status, "signed_on": p.signed_on, "signed_ip": p.signed_ip, "method": p.signature_method or "Click",
		"signature_url": p.signature_file,
	} for p in sorted((p for p in doc.participants if cint(p.is_signer)), key=lambda p: cint(p.sign_order))]


def render_visible(doc, access: dict[str, FieldAcc]) -> tuple[dict, str]:
	"""(values, html) for one viewer: only the fields `access` leaves visible, the text rendered with just those, and
	who signs (or signed) in the signature boxes."""
	values = {f.field_key: f.value for f in doc.fields if access.get(f.field_key, "hidden") != "hidden"}
	return values, render(printed_body(doc), **{**build_render_inputs(doc, values=values, signed=True), "access": access})


def company_logo_url() -> str | None:
	"""The default company's logo; render() drops anything that isn't a local file URL."""
	company = frappe.defaults.get_global_default("company")
	return frappe.db.get_value("Company", company, "company_logo") if company else None
