# Copyright (c) 2026, Possibleworks and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document

from possibleworks.contracts.definition import check_definition
from possibleworks.contracts.participants import check_participants
from possibleworks.contracts.access import check_contract_changes


class PossibleworksContract(Document):
	def validate(self):
		check_contract_changes(self)
		if frappe.db.get_value("Contract Space", self.space, "space_for") != "Contracts":
			frappe.throw(_("A contract must live in a space for Contracts."))
		check_participants(self)
		check_definition(self)
