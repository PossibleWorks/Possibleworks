# Copyright (c) 2026, Possibleworks and contributors
# For license information, please see license.txt

"""Fields that let a Stock Entry (Material Receipt) record a local purchase (LPV) the
way a Purchase Receipt records a supplier delivery: document details, accepted and
rejected quantities, a rate with a discount, totals and terms. The behaviour behind
them lives in possibleworks/finance/local_purchase.py.

Stock Entry Detail is not in the Custom Field fixtures list, so these are created here,
the same way the Purchase Indent link fields are.
"""

from frappe.custom.doctype.custom_field.custom_field import create_custom_fields

ON_RECEIPT = "eval:doc.purpose=='Material Receipt'"
ON_RECEIPT_ROW = "eval:parent.purpose=='Material Receipt'"
CURRENCY = "Company:company:default_currency"


def execute():
	create_custom_fields(
		{
			"Stock Entry": [
				{
					"fieldname": "custom_lpv_section",
					"label": "Purchase Details",
					"fieldtype": "Section Break",
					"insert_after": "custom_assigned_to",
					"depends_on": ON_RECEIPT,
				},
				{
					"fieldname": "custom_document_received",
					"label": "Document Received",
					"fieldtype": "Select",
					"options": "\nInvoice\nDC\nBoth",
					"insert_after": "custom_lpv_section",
					"depends_on": ON_RECEIPT,
				},
				{
					"fieldname": "custom_dc_number",
					"label": "DC Number",
					"fieldtype": "Data",
					"insert_after": "custom_document_received",
					"depends_on": "eval:['DC','Both'].includes(doc.custom_document_received)",
				},
				{
					"fieldname": "custom_dc_date",
					"label": "DC Date",
					"fieldtype": "Date",
					"insert_after": "custom_dc_number",
					"depends_on": "eval:['DC','Both'].includes(doc.custom_document_received)",
				},
				{
					"fieldname": "custom_lpv_column",
					"fieldtype": "Column Break",
					"insert_after": "custom_dc_date",
				},
				{
					"fieldname": "custom_invoice_no",
					"label": "Invoice No",
					"fieldtype": "Data",
					"insert_after": "custom_lpv_column",
					"depends_on": "eval:['Invoice','Both'].includes(doc.custom_document_received)",
				},
				{
					"fieldname": "custom_invoice_date",
					"label": "Invoice Date",
					"fieldtype": "Date",
					"insert_after": "custom_invoice_no",
					"depends_on": "eval:['Invoice','Both'].includes(doc.custom_document_received)",
				},
				{
					"fieldname": "custom_lpv_totals_section",
					"label": "Totals",
					"fieldtype": "Section Break",
					"insert_after": "total_amount",
					"depends_on": ON_RECEIPT,
				},
				{
					"fieldname": "custom_total_qty",
					"label": "Total Quantity",
					"fieldtype": "Float",
					"read_only": 1,
					"no_copy": 1,
					"insert_after": "custom_lpv_totals_section",
				},
				{
					"fieldname": "custom_net_total",
					"label": "Total",
					"fieldtype": "Currency",
					"options": CURRENCY,
					"read_only": 1,
					"no_copy": 1,
					"insert_after": "custom_total_qty",
				},
				{
					"fieldname": "custom_apply_discount_on",
					"label": "Apply Additional Discount On",
					"fieldtype": "Select",
					"options": "Grand Total\nNet Total",
					"default": "Grand Total",
					"insert_after": "custom_net_total",
				},
				{
					"fieldname": "custom_additional_discount_percentage",
					"label": "Additional Discount Percentage",
					"fieldtype": "Float",
					"insert_after": "custom_apply_discount_on",
				},
				{
					"fieldname": "custom_discount_amount",
					"label": "Additional Discount Amount",
					"fieldtype": "Currency",
					"options": CURRENCY,
					"read_only": 1,
					"no_copy": 1,
					"insert_after": "custom_additional_discount_percentage",
				},
				{
					"fieldname": "custom_lpv_totals_column",
					"fieldtype": "Column Break",
					"insert_after": "custom_discount_amount",
				},
				{
					"fieldname": "custom_grand_total",
					"label": "Grand Total",
					"fieldtype": "Currency",
					"options": CURRENCY,
					"read_only": 1,
					"no_copy": 1,
					"insert_after": "custom_lpv_totals_column",
				},
				{
					"fieldname": "custom_rounded_total",
					"label": "Rounded Total",
					"fieldtype": "Currency",
					"options": CURRENCY,
					"read_only": 1,
					"no_copy": 1,
					"insert_after": "custom_grand_total",
				},
				{
					"fieldname": "custom_lpv_terms_section",
					"label": "Terms and Conditions",
					"fieldtype": "Section Break",
					"insert_after": "custom_rounded_total",
					"depends_on": ON_RECEIPT,
				},
				{
					"fieldname": "custom_tc_name",
					"label": "Terms",
					"fieldtype": "Link",
					"options": "Terms and Conditions",
					"insert_after": "custom_lpv_terms_section",
				},
				{
					"fieldname": "custom_terms",
					"label": "Terms and Conditions",
					"fieldtype": "Text Editor",
					"insert_after": "custom_tc_name",
				},
			],
			"Stock Entry Detail": [
				{
					"fieldname": "custom_warranty",
					"label": "Warranty",
					"fieldtype": "Data",
					"insert_after": "description",
					"depends_on": ON_RECEIPT_ROW,
				},
				{
					"fieldname": "custom_rejected_qty",
					"label": "Rejected Qty",
					"fieldtype": "Float",
					"insert_after": "qty",
					"depends_on": ON_RECEIPT_ROW,
				},
				{
					"fieldname": "custom_rejected_warehouse",
					"label": "Rejected Warehouse",
					"fieldtype": "Link",
					"options": "Warehouse",
					"insert_after": "t_warehouse",
					"depends_on": ON_RECEIPT_ROW,
				},
				{
					"fieldname": "custom_rate",
					"label": "Rate",
					"fieldtype": "Currency",
					"options": CURRENCY,
					"insert_after": "basic_rate",
					"depends_on": ON_RECEIPT_ROW,
				},
				{
					"fieldname": "custom_amount",
					"label": "Amount",
					"fieldtype": "Currency",
					"options": CURRENCY,
					"read_only": 1,
					"insert_after": "custom_rate",
					"depends_on": ON_RECEIPT_ROW,
				},
				# Set by the server on the line it adds to book rejected stock.
				{
					"fieldname": "custom_is_rejected_row",
					"label": "Rejected Stock Line",
					"fieldtype": "Check",
					"read_only": 1,
					"insert_after": "custom_amount",
				},
				{
					"fieldname": "custom_rejected_for_idx",
					"label": "Rejected Stock For Row",
					"fieldtype": "Int",
					"read_only": 1,
					"insert_after": "custom_is_rejected_row",
					"depends_on": "eval:doc.custom_is_rejected_row",
				},
				{
					"fieldname": "custom_purchase_indent",
					"label": "Purchase Indent",
					"fieldtype": "Link",
					"options": "Purchase Indent",
					"read_only": 1,
					"insert_after": "material_request_item",
				},
				{
					"fieldname": "custom_purchase_indent_item",
					"label": "Purchase Indent Item",
					"fieldtype": "Data",
					"read_only": 1,
					"hidden": 1,
					"insert_after": "custom_purchase_indent",
				},
			],
		},
		update=True,
	)
