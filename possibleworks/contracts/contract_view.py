# Copyright (c) 2026, Possibleworks and contributors
# For license information, please see license.txt

"""The contract page's read: one contract as one staff user may see it. Hidden fields never leave the server."""

import frappe
from frappe.utils import get_fullname

from possibleworks.contracts import activity
from possibleworks.contracts.access import CONTRACT, contract_access, contract_can, field_access, require_contract_permission
from possibleworks.contracts.render import fmt_value
from possibleworks.contracts.render_inputs import render_visible
from possibleworks.contracts.sending import default_message
from possibleworks.contracts.signing import turn_method
from possibleworks.contracts.types import PARTY_KEYS, Actor

DOC_KEYS = ("name", "title", "space", "template", "status", "owner", "creation", "sent_on", "expires_on",
	"completed_on", "body_html", "source_pdf", "signed_pdf")
ROLE_KEYS = ("role_key", "label", "party_key", "is_signer", "sign_order", "signature_method")
# Never the token, code or signing-device columns.
PARTICIPANT_KEYS = ("name", "role_key", "party_key", "user", "full_name", "email", "mobile", "access", "is_signer",
	"sign_order", "signature_method", "status", "signed_on")
FIELD_KEYS = ("field_key", "label", "fieldtype", "options", "description", "required")


def _rows(rows, keys) -> list[dict]:
	return [{k: r.get(k) for k in keys} for r in rows]


def _participants(doc) -> list[dict]:
	# display_name is for showing only; full_name stays as stored, so sending the rows back to save_draft changes nothing.
	return [{**row, "display_name": row["full_name"] or (row["user"] and get_fullname(row["user"])) or row["email"]}
		for row in _rows(doc.participants, PARTICIPANT_KEYS)]


def _fields(doc, visible) -> list[dict]:
	"""The fields the caller can see; filled_by is the signing role that fills one (None: the contract's editors do)."""
	signers = {r.role_key for r in doc.roles if r.is_signer}
	fills = {a.field_key: a.role_key for a in doc.field_access if a.access == "Write" and a.role_key in signers}
	return [{**row, "filled_by": fills.get(row["field_key"])}
		for row in _rows([f for f in doc.fields if f.field_key in visible], FIELD_KEYS)]


def _links(doc, user: str) -> list[dict]:
	"""Titles only for linked contracts the caller can read (one permission-filtered query); the number otherwise."""
	names = [r.linked_contract for r in doc.links]
	titles = dict(frappe.get_list(CONTRACT, filters={"name": ["in", names]}, fields=["name", "title"], user=user,
		limit_page_length=0, as_list=True)) if names else {}
	return [{"linked_contract": r.linked_contract, "relation": r.relation, "title": titles.get(r.linked_contract)}
		for r in doc.links]


def get_contract(name: str, user: str) -> dict:
	"""{doc, my_access, my_field_access, can, me}. Needs read. Hidden fields are left out everywhere (definitions,
	values, access map, rendered html); private_note goes to the owner only."""
	require_contract_permission(name, "read", user)
	doc = frappe.get_doc(CONTRACT, name)
	# The home's "recent" list reads these (once a day per user). A GET only commits when asked.
	activity.log(name, "Viewed", Actor(user=user))
	frappe.local.flags.commit = True
	access = field_access(doc, Actor(user=user))
	visible = {k: a for k, a in access.items() if a != "hidden"}
	# Rendered with the caller's own access, so a hidden chip is dropped (check_definition keeps them out of the text anyway).
	values, html = render_visible(doc, access)
	can = contract_can(doc, user)
	out = {
		**{k: doc.get(k) for k in DOC_KEYS},
		"modified": str(doc.modified),
		"owner_name": get_fullname(doc.owner),
		"space_name": frappe.db.get_value("Contract Space", doc.space, "space_name"),
		"html": html,
		"parties": _rows(doc.parties, PARTY_KEYS),
		"roles": _rows(doc.roles, ROLE_KEYS),
		"participants": _participants(doc),
		"fields": _fields(doc, visible),
		"field_values": values,
		# Numbers and dates as the letter prints them, for read-only display; field_values stays the stored text.
		"field_display": {f.field_key: fmt_value(values[f.field_key], f.fieldtype) for f in doc.fields
			if f.fieldtype in ("Number", "Date") and values.get(f.field_key) not in (None, "")},
		"links": _links(doc, user),
		"default_message": default_message(doc),  # pre-fills the send form
		"has_signed_copy": bool(doc.signed_pdf),
		# The method the Sign button signs with (None when it isn't the caller's turn); the server's rule, not a guess.
		"my_signature_method": turn_method(doc, user) if can["sign"] else None,
	}
	if doc.owner == user:
		out["private_note"] = doc.private_note
	return {"doc": out, "my_access": contract_access(doc, user), "my_field_access": visible, "can": can,
		"me": user}
