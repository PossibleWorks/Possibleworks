# Copyright (c) 2026, Possibleworks and contributors
# For license information, please see license.txt

"""Participant rows: a user row must be an enabled staff (System User) account. One rule, used on every contract save."""

import frappe
from frappe import _


def check_participants(doc) -> None:
	for p in doc.get("participants") or []:
		if p.user and frappe.db.get_value("User", p.user, ["enabled", "user_type"]) != (1, "System User"):
			frappe.throw(_("{0} is not an enabled staff user. Add them by email instead.").format(p.user))
		p.is_staff = 1 if p.user else 0
