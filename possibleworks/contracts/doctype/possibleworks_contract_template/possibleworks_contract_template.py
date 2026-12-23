# Copyright (c) 2026, Possibleworks and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document

from possibleworks.contracts.definition import check_definition
from possibleworks.contracts.sanitize import sanitize_changed_body


class PossibleworksContractTemplate(Document):
	def validate(self):
		sanitize_changed_body(self)
		if frappe.db.get_value("Contract Space", self.space, "space_for") != "Templates":
			frappe.throw(_("A template must live in a space for Templates."))
		check_definition(self)
