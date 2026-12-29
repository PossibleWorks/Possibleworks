# Copyright (c) 2026, Possibleworks and contributors
# For license information, please see license.txt

"""Base for insert-only rows (contract versions, activity). Rows are written by their service (versions.py,
activity.py, which set flags.via_writer) and never change. Deletion is allowed only where Frappe itself needs it
(install, migrate, uninstall); a deleted contract removes its rows in its own on_trash (a plain SQL delete)."""

import frappe
from frappe.model.document import Document


def refuse_delete(doc) -> None:
	"""on_trash guard for contract-owned rows: only Frappe itself deletes them (install, migrate, uninstall)."""
	flags = frappe.flags
	if not (flags.in_install or flags.in_migrate or flags.in_uninstall):
		frappe.throw(frappe._("{0} rows cannot be deleted.").format(doc.doctype), frappe.PermissionError)


class AppendOnly(Document):
	def before_insert(self):
		# Only the sanctioned writers set this flag, so not even ignore_permissions callers (REST as Administrator) can forge a row.
		if not self.flags.via_writer:
			frappe.throw(frappe._("{0} rows are written by the system only.").format(self.doctype), frappe.PermissionError)

	def validate(self):
		if not self.is_new():
			frappe.throw(frappe._("{0} rows cannot be changed.").format(self.doctype), frappe.PermissionError)

	def on_trash(self):
		refuse_delete(self)
