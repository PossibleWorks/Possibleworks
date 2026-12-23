# Copyright (c) 2026, Possibleworks and contributors
# For license information, please see license.txt

"""Adds a Remarks box to the forms that have none in stock ERPNext, so users
can leave a note on any document they create from the PW app.

Every form gets the same field, `custom_remarks_note`. The `custom_` names
ERPNext already uses (`custom_remarks` on Payment Entry, `custom_remark` on
Journal Entry) are tick boxes, so this name avoids clashing with them.
Purchase Order is not listed: it already has a standard `remarks` field.

Bank Transaction lines are submitted as soon as a statement is imported, so
their remarks stay editable after submit.
"""

import frappe
from frappe.custom.doctype.custom_field.custom_field import create_custom_fields

FIELDNAME = "custom_remarks_note"

# Form → the field the Remarks box goes after in Frappe's own form view
REMARKS_AFTER = {
	"Supplier Quotation": "terms",
	"Request for Quotation": "message_for_supplier",
	"Quotation": "terms",
	"Sales Order": "terms",
	"Delivery Note": "terms",
	"Landed Cost Voucher": "distribute_charges_based_on",
	"Payment Request": "subject",
	"Payment Order": "party",
	"Bank Transaction": "description",
	"Customer": "customer_details",
	"Supplier": "supplier_details",
	"Item": "description",
}

ALLOW_ON_SUBMIT = {"Bank Transaction"}


def execute():
	fields = {}
	for doctype, after in REMARKS_AFTER.items():
		if not frappe.db.exists("DocType", doctype):
			continue
		meta = frappe.get_meta(doctype)
		if not meta.has_field(after):
			after = meta.fields[-1].fieldname if meta.fields else None
		fields[doctype] = [
			{
				"fieldname": FIELDNAME,
				"label": "Remarks",
				"fieldtype": "Small Text",
				"insert_after": after,
				"allow_on_submit": 1 if doctype in ALLOW_ON_SUBMIT else 0,
				"no_copy": 1,
			}
		]
	create_custom_fields(fields, update=True)
