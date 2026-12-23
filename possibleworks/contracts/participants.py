# Copyright (c) 2026, Possibleworks and contributors
# For license information, please see license.txt

"""Who a participant is: a user row must be an enabled staff (System User) account (checked on every contract save);
an email is one address; a mobile is E.164."""

import re
from collections import Counter

import frappe
from frappe import _
from frappe.utils import cint, validate_email_address

E164 = re.compile(r"^\+[1-9]\d{7,14}$")


def is_one_email(email: str) -> bool:
	"""Exactly one valid address (validate_email_address alone accepts a comma-separated list)."""
	return not re.search(r"[\s,;]", email) and bool(validate_email_address(email))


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
	# A role may have several signers (two company signatories), but not one whose people fill fields:
	# two people filling the same field would each overwrite what the other signed.
	fillers = {a.role_key for a in doc.get("field_access") or [] if a.access == "Write"}
	signers = Counter(p.role_key for p in doc.get("participants") or [] if cint(p.is_signer) and p.role_key in fillers)
	labels = {r.role_key: r.label for r in doc.get("roles") or []}
	for role_key, n in signers.items():
		if n > 1:
			frappe.throw(_("{0} fills fields, so only one person can sign as {0}.").format(labels.get(role_key) or role_key))
