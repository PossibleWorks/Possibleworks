# Copyright (c) 2026, Possibleworks and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document

from possibleworks.contracts.definition import check_definition
from possibleworks.contracts.participants import check_participants
from possibleworks.contracts.access import ACTIVITY, VERSION, check_contract_changes, stored_state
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

	def on_trash(self):
		# A sent or signed contract keeps its audit trail; only server flows (ignore_permissions) may delete one.
		if self.status != "Draft" and not self.flags.ignore_permissions:
			frappe.throw(_("Only a draft contract can be deleted."))
		# The history rows refuse deletion on their own; a plain SQL delete is the sanctioned way to drop them with their contract.
		for dt in (VERSION, ACTIVITY):
			frappe.db.delete(dt, {"possibleworks_contract": self.name})
