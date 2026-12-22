# Copyright (c) 2026, Possibleworks and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.utils.nestedset import NestedSet

from possibleworks.contracts.access import check_space_move


class ContractSpace(NestedSet):
	nsm_parent_field = "parent_contract_space"

	def validate(self):
		check_space_move(self)
		if "%" in (self.space_name or ""):  # frappe.db.escape doubles a % in the raw permission conditions
			frappe.throw(_("A space name can't contain %."))
		if self.parent_contract_space:
			parent_for = frappe.db.get_value("Contract Space", self.parent_contract_space, "space_for")
			if parent_for != self.space_for:
				frappe.throw(_("A sub-space must be for {0}, like its parent.").format(frappe.bold(parent_for)))
