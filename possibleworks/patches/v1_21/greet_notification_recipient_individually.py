# Copyright (c) 2026, Possibleworks and contributors
# For license information, please see license.txt

"""Approval emails greet the one person they are sent to.

The approval Notifications were set up on each site with a greeting that looked up
every holder of the role and listed them all: "Dear A, B, C". They are now sent one
per recipient (overrides/notification.py), so the greeting becomes that recipient's
name, keeping the template's own fallback ("Approver") for an address with no name.

Only Notifications still carrying the role lookup are touched; one whose greeting has
been edited into some other shape is left alone and named in the output.
"""

import re

import frappe

ROLE_LOOKUP = re.compile(
	r"\{%-?\s*set _approver_names = \[\]\s*-?%\}.*?\{%-?\s*endfor\s*-?%\}(?:\s*\{%-?\s*endfor\s*-?%\})?",
	re.S,
)
GREETING = re.compile(
	r"\{\{-?\s*_approver_names\s*\|\s*join\([^)]*\)\s+if\s+_approver_names\s+else\s+(\"[^\"]*\"|'[^']*')\s*-?\}\}"
)
NEW_GREETING = r"{{ recipient.full_name if recipient and recipient.full_name else \1 }}"


def execute():
	for name in frappe.get_all(
		"Notification", filters={"message": ["like", "%_approver_names%"]}, pluck="name"
	):
		doc = frappe.get_doc("Notification", name)
		message = GREETING.sub(NEW_GREETING, ROLE_LOOKUP.sub("", doc.message, count=1))
		if "_approver_names" in message:
			print(f"Notification {name!r}: greeting not in the expected shape, left unchanged")
			continue
		doc.message = message
		doc.save(ignore_permissions=True)
