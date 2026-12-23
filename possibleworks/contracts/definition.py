# Copyright (c) 2026, Possibleworks and contributors
# For license information, please see license.txt

"""Definition checks shared by templates and contracts.

Works on any doc with parties / roles / fields / field_access / body_html, so a contract
(which copies the template's child tables) can reuse it unchanged.
"""

from collections import Counter

import frappe
from frappe import _

from possibleworks.contracts.fields import validate_field_definition, validate_field_key
from possibleworks.contracts.render import extract_condition_keys, extract_field_keys


def check_definition(doc) -> None:
	if doc.get("source_pdf") and (doc.body_html or doc.fields or doc.field_access):
		# Sign a PDF: the uploaded file is the whole text (content_hash and the signed copy cover only it).
		frappe.throw(_("A contract made from an uploaded PDF has no text or fields of its own."))
	_check_unique(doc.parties, "party_key", _("party"))
	_check_unique(doc.roles, "role_key", _("role"))
	_check_unique(doc.fields, "field_key", _("field"))
	for f in doc.fields:
		validate_field_key(f.field_key)
		validate_field_definition(f.fieldtype, f.options)

	parties = {p.party_key for p in doc.parties}
	roles = {r.role_key: r for r in doc.roles}
	fields = {f.field_key: f for f in doc.fields}
	for r in doc.roles:
		if r.is_signer and not r.party_key:
			frappe.throw(_("Every signer needs a party"))
		if r.party_key and r.party_key not in parties:
			frappe.throw(_("Role {0} has an unknown party {1}").format(r.role_key, r.party_key))
	for (field, role), n in Counter((a.field_key, a.role_key) for a in doc.field_access).items():
		if n > 1:
			frappe.throw(_("Duplicate access row for {0} and {1}").format(field, role))
	for a in doc.field_access:
		if a.field_key not in fields:
			frappe.throw(_("Access refers to an unknown field {0}").format(a.field_key))
		if a.role_key not in roles:
			frappe.throw(_("Access refers to an unknown role {0}").format(a.role_key))

	_check_text_fields(doc, fields, roles)
	check_signing_order(doc)


def _check_unique(rows, key: str, kind: str) -> None:
	if not all((r.get(key) or "").strip() for r in rows):
		frappe.throw(_("Key is required for every {0} row").format(kind))
	for value, n in Counter(r.get(key) for r in rows).items():
		if n > 1:
			frappe.throw(_("Duplicate key {0}").format(value))


def _check_text_fields(doc, fields, roles) -> None:
	in_text = extract_field_keys(doc.body_html)
	for key in sorted(in_text - fields.keys()):
		frappe.throw(_("Field {0} is used in the text but not defined").format(key))
	hidden = [a for a in doc.field_access if a.access == "Hidden"]
	for a in hidden:
		if a.field_key in in_text:
			frappe.throw(_("Field {0} is in the text, so it cannot be hidden from {1}").format(
				fields[a.field_key].label, roles[a.role_key].label))
	if extract_condition_keys(doc.body_html) & {a.field_key for a in hidden}:
		frappe.throw(_("Conditional text cannot depend on a hidden field"))


def check_signing_order(doc, signers=None) -> None:
	"""A signer whose role fills fields signs before everyone else. `signers` defaults to the signer roles;
	sending passes the signer participants, whose own order decides the turns."""
	labels = {r.role_key: r.label for r in doc.roles}
	signers = [r for r in doc.roles if r.is_signer] if signers is None else signers
	fillers = {a.role_key for a in doc.field_access if a.access == "Write"}
	for r in signers:
		if r.role_key in fillers and any((o.sign_order or 0) <= (r.sign_order or 0) for o in signers if o is not r):
			frappe.throw(_("{0} fills fields, so {0} must sign first").format(labels.get(r.role_key) or r.role_key))
