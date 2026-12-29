# Copyright (c) 2026, Possibleworks and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document

from possibleworks.contracts.fields import validate_field_definition, validate_field_key


class ContractDataField(Document):
	def validate(self):
		validate_field_key(self.field_key)
		validate_field_definition(self.fieldtype, self.options)
		if not self.is_new() and self.has_value_changed("field_key"):
			frappe.throw(_("Field key cannot be changed once created."))
