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
	"""Give `user` exactly one contract role (or none) and note the change on the User.
	Users whose roles come from Role Profiles get the matching one-role profile instead,
	because User.validate rebuilds their roles from profiles and would drop a bare role."""
	role = role or None
	if role not in (*CONTRACT_ROLES, None):
		frappe.throw(_("Role must be one of {0}, or empty.").format(", ".join(CONTRACT_ROLES)))
	doc = frappe.get_doc("User", user)
	if doc.user_type != "System User" or doc.name in ("Administrator", "Guest"):
		frappe.throw(_("Contract roles can only be given to system users."))
	before = _contract_role({r.role for r in doc.roles})
	if before == role:
		return
	table, field = ("role_profiles", "role_profile") if doc.get("role_profiles") else ("roles", "role")
	doc.set(table, [r for r in doc.get(table) if r.get(field) not in CONTRACT_ROLES])
	if role:
		doc.append(table, {field: role})
	if table == "role_profiles":
		# Strip a bare contract role too, so the profiles alone decide.
		doc.set("roles", [r for r in doc.roles if r.role not in CONTRACT_ROLES])
	if not role and not _keeps_desk_access(doc):
		frappe.throw(
			_("{0} has no other roles, so removing their Contracts role would remove their access to PossibleWorks. Give them another role first.").format(doc.full_name or user)
		)
	doc.flags.ignore_permissions = True  # the caller is a Contract Admin, who need not have User write rights
	doc.save()
	if doc.user_type != "System User":  # safety net: the transaction rolls back
		frappe.throw(_("{0} would lose access to PossibleWorks, so the change was not saved.").format(doc.full_name or user))
	if _contract_role(set(frappe.get_roles(user))) != role:
		frappe.throw(_("The contract role of {0} could not be changed. Check the user's Role Profiles.").format(user))
	doc.add_comment(
		"Info", _("Contract role changed from {0} to {1} by {2}").format(before or NO_ACCESS, role or NO_ACCESS, changed_by)
	)


def _contract_role(roles: set[str]) -> str | None:
	return next((r for r in CONTRACT_ROLES if r in roles), None)


def _keeps_desk_access(doc) -> bool:
	"""Whether the user's roles, once their profiles are expanded, still include a desk role (else Frappe makes them a Website User)."""
	if doc.get("role_profiles"):
		roles = {r.role for p in doc.role_profiles for r in frappe.get_cached_doc("Role Profile", p.role_profile).roles}
	else:
		roles = {r.role for r in doc.roles}
	roles -= set(CONTRACT_ROLES)
	return bool(roles) and bool(frappe.db.exists("Role", {"name": ["in", list(roles)], "desk_access": 1}))
