# Copyright (c) 2026, Possibleworks and contributors
# For license information, please see license.txt

from frappe.model.document import Document

from possibleworks.contracts.access import reject_standalone_child_save


class PossibleworksContractFieldAccess(Document):
	def validate(self):
		reject_standalone_child_save(self)
