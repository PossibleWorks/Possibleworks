# Copyright (c) 2026, Possibleworks and contributors
# For license information, please see license.txt

"""Participant rows: a user row must be an enabled staff (System User) account. One rule, used on every contract save."""

import frappe
from frappe import _


def require_staff_user(user: str) -> None:
	if frappe.db.get_value("User", user, ["enabled", "user_type"]) != (1, "System User"):
		frappe.throw(_("{0} is not an enabled staff user. Add them by email instead.").format(user))


def check_participants(doc, stored) -> None:
	"""Only new or re-pointed rows are checked, so a participant who later leaves never blocks a save. `stored` is None for a new contract."""
	known = {p.get("user") for p in stored.participants} if stored else set()
	for p in doc.get("participants") or []:
		if p.user and p.user not in known:
			require_staff_user(p.user)
		p.is_staff = 1 if p.user else 0
