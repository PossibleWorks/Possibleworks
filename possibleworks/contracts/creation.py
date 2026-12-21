# Copyright (c) 2026, Possibleworks and contributors
# For license information, please see license.txt

"""Create a contract, blank or from a template. Frappe checks permissions on insert (the contract hooks)."""

import frappe
from frappe import _
from frappe.utils import validate_email_address

from possibleworks.contracts.access import CONTRACT, TEMPLATE
from possibleworks.contracts.sanitize import sanitize
from possibleworks.contracts.templates import CHILD_FIELDS, template_dict
from possibleworks.contracts.types import Access

ACCESS_LEVELS = ("View", "Fill", "Edit", "Full")
PERSON_KEYS = ("user", "email", "full_name", "mobile")
# A participant takes these from the role it fills.
ROLE_KEYS = ("party_key", "is_signer", "sign_order", "signature_method")


def _participant_row(data, roles: dict) -> dict:
	"""One validated participant row; only allowlisted keys are read."""
	if not isinstance(data, dict):
		frappe.throw(_("Each participant must be an object."))
	access: Access | None = data.get("access")
	if access not in ACCESS_LEVELS:
		frappe.throw(_("Participant access must be one of {0}.").format(", ".join(ACCESS_LEVELS)))
	row = {"access": access, **{k: data[k] for k in PERSON_KEYS if data.get(k)}}
	if row.get("user"):
		if frappe.db.get_value("User", row["user"], ["enabled", "user_type"]) != (1, "System User"):
			frappe.throw(_("{0} is not an enabled staff user. Add them by email instead.").format(row["user"]))
		row["is_staff"] = 1
	elif row.get("email") and row.get("full_name"):
		validate_email_address(row["email"], throw=True)
	else:
		frappe.throw(_("A participant needs a user, or an email and a full name."))
	if data.get("role_key"):
		role = roles.get(data["role_key"])
		if not role:
			frappe.throw(_("Unknown role {0}.").format(data["role_key"]))
		row.update(role_key=role.role_key, **{k: role.get(k) for k in ROLE_KEYS})
	return row


def _create(values: dict, participants: list[dict]) -> str:
	doc = frappe.get_doc({"doctype": CONTRACT, **values})
	roles = {r.role_key: r for r in doc.roles}
	for p in participants or []:
		doc.append("participants", _participant_row(p, roles))
	doc.insert()
	return doc.name


def create_from_template(template: str, space: str, title: str, participants: list[dict]) -> str:
	"""Copy the template's body, parties, roles, fields and access; later template edits never reach the contract."""
	tpl = frappe.get_doc(TEMPLATE, template)
	tpl.check_permission("read")
	src = template_dict(tpl)
	return _create({
		"title": title, "space": space, "template": tpl.name,
		"body_html": sanitize(src["body_html"] or ""),
		"reminder_every_days": src["reminder_every_days"],
		**{t: src[t] for t in CHILD_FIELDS},
	}, participants)


def create_blank(space: str, title: str) -> str:
	return _create({"title": title, "space": space}, [])
