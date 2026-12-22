# Copyright (c) 2026, Possibleworks and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document

from possibleworks.contracts.definition import check_definition
from possibleworks.contracts.participants import check_participants
from possibleworks.contracts.access import ACTIVITY, TASK, VERSION, check_contract_changes, stored_state
from possibleworks.contracts.status import content_changed, on_content_change
from possibleworks.contracts.values import check_value_changes


class PossibleworksContract(Document):
	def validate(self):
		stored = None if self.is_new() else stored_state(self)
		check_contract_changes(self, stored)
		if frappe.db.get_value("Contract Space", self.space, "space_for") != "Contracts":
			frappe.throw(_("A contract must live in a space for Contracts."))
		check_participants(self, stored)
		check_definition(self)
		check_value_changes(self)
		if (before := self.get_doc_before_save()) and content_changed(before, self):
			on_content_change(self)

	def on_trash(self):
		# A sent or signed contract keeps its audit trail; only server flows (ignore_permissions) may delete one.
		if self.status != "Draft" and not self.flags.ignore_permissions:
			frappe.throw(_("Only a draft contract can be deleted."))
		# History rows refuse deletion on their own and tasks have no delete permission; a plain SQL delete drops them with their contract.
		for dt in (VERSION, ACTIVITY, TASK):
			frappe.db.delete(dt, {"possibleworks_contract": self.name})
