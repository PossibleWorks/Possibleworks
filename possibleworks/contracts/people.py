# Copyright (c) 2026, Possibleworks and contributors
# For license information, please see license.txt
"""Who holds a Contracts role. Callers check that the actor is a Contract Admin."""

import frappe
from frappe import _

CONTRACT_ROLES = ("Contract Admin", "Contract User")  # strongest first
NO_ACCESS = "No access"


def list_people() -> list[dict]:
	users = frappe.get_all(
		"User",
		filters={"enabled": 1, "user_type": "System User", "name": ["not in", ("Administrator", "Guest")]},
		fields=["name", "full_name"],
		order_by="full_name asc",
		limit_page_length=0,
	)
	held = frappe.get_all(
		"Has Role", filters={"parenttype": "User", "role": ["in", CONTRACT_ROLES]}, fields=["parent", "role"]
	)
	roles: dict[str, str] = {}
	for h in held:
		if h.parent not in roles or h.role == CONTRACT_ROLES[0]:
			roles[h.parent] = h.role
	return [{"user": u.name, "full_name": u.full_name, "contract_role": roles.get(u.name)} for u in users]


def set_role(user: str, role: str | None, changed_by: str) -> None:
	"""Give `user` exactly one contract role (or none) and note the change on the User."""
	role = role or None
	if role not in (*CONTRACT_ROLES, None):
		frappe.throw(_("Role must be one of {0}, or empty.").format(", ".join(CONTRACT_ROLES)))
	doc = frappe.get_doc("User", user)
	if doc.user_type != "System User" or doc.name in ("Administrator", "Guest"):
		frappe.throw(_("Contract roles can only be given to system users."))
	before = next((r for r in CONTRACT_ROLES if r in {x.role for x in doc.roles}), None)
	if before == role:
		return
	doc.set("roles", [r for r in doc.roles if r.role not in CONTRACT_ROLES])
	if role:
		doc.append("roles", {"role": role})
	doc.flags.ignore_permissions = True  # the caller is a Contract Admin, who need not have User write rights
	doc.save()
	doc.add_comment(
		"Info", _("Contract role changed from {0} to {1} by {2}").format(before or NO_ACCESS, role or NO_ACCESS, changed_by)
	)
