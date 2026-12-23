# Copyright (c) 2026, Possibleworks and contributors
# For license information, please see license.txt

import frappe
from frappe.model.document import Document

from possibleworks.contracts.append_only import refuse_delete


class PossibleworksContractTask(Document):
	def validate(self):
		# Only the task services (tasks.py, status.py) set this flag, so no REST save (not even as Administrator) edits a task.
		if not self.flags.via_writer:
			frappe.throw(frappe._("Contract tasks change only through their own actions."), frappe.PermissionError)

	def on_trash(self):
		# A contract's own delete drops its tasks with a plain SQL delete.
		refuse_delete(self)
