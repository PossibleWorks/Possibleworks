# Copyright (c) 2026, Possibleworks and contributors
# For license information, please see license.txt

"""Base for insert-only rows (contract versions, activity). Rows are written with ignore_permissions by their
service (versions.py, activity.py) and never change. Deletion is allowed only where Frappe itself needs it
(install, migrate, uninstall); a deleted contract removes its rows in its own on_trash (a plain SQL delete)."""

import frappe
from frappe.model.document import Document


class AppendOnly(Document):
	def validate(self):
		if not self.is_new():
			frappe.throw(frappe._("{0} rows cannot be changed.").format(self.doctype), frappe.PermissionError)

	def on_trash(self):
		flags = frappe.flags
		if not (flags.in_install or flags.in_migrate or flags.in_uninstall):
			frappe.throw(frappe._("{0} rows cannot be deleted.").format(self.doctype), frappe.PermissionError)
