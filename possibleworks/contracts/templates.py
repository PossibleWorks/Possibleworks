# Copyright (c) 2026, Possibleworks and contributors
# For license information, please see license.txt

"""Template save and read for the API: sanitize the body, copy only allowlisted fields."""

import frappe

from possibleworks.contracts.access import TEMPLATE
from possibleworks.contracts.render import sanitize

TOP_FIELDS = ("title", "space", "body_html", "default_message", "default_signature_method",
	"reminder_every_days", "valid_for_days")
# Child rows: only these keys are copied, so name/parent/owner/docstatus can never be set.
CHILD_FIELDS = {
	"parties": ("party_key", "label"),
	"roles": ("role_key", "label", "party_key", "is_signer", "sign_order", "signature_method"),
	"fields": ("field_key", "label", "fieldtype", "options", "description", "required"),
	"field_access": ("field_key", "role_key", "access"),
}


def _rows(data: dict, table: str) -> list[dict]:
	rows = data[table] or []
	if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
		frappe.throw(frappe._("{0} must be a list of objects.").format(table))
	return [{k: r[k] for k in CHILD_FIELDS[table] if k in r} for r in rows]


def save_template(data: dict) -> str:
	"""Insert or update; Frappe checks permissions (the template hooks), nothing is bypassed."""
	values = {k: data[k] for k in TOP_FIELDS if k in data}
	if "body_html" in values:
		values["body_html"] = sanitize(values["body_html"])
	tables = {t: _rows(data, t) for t in CHILD_FIELDS if t in data}
	if data.get("name"):
		doc = frappe.get_doc(TEMPLATE, data["name"])
		doc.update(values)
		for t, rows in tables.items():
			doc.set(t, rows)
		doc.save()
	else:
		doc = frappe.get_doc({"doctype": TEMPLATE, **values, **tables})
		doc.insert()
	return doc.name


def template_dict(doc) -> dict:
	"""Plain reply for the editor: allowlisted fields only."""
	out = {"name": doc.name, **{k: doc.get(k) for k in TOP_FIELDS}}
	for t, keys in CHILD_FIELDS.items():
		out[t] = [{k: r.get(k) for k in keys} for r in doc.get(t)]
	return out
