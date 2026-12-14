# Copyright (c) 2026, Possibleworks and contributors
# For license information, please see license.txt

"""Adds the field holding who may approve a Purchase Receipt (finance/receipt_approval.py).

Receipts already waiting for approval keep an empty field, which means the old rule:
any holder of the approver role. Only receipts sent for approval from now on are routed
to their requester.
"""

from frappe.custom.doctype.custom_field.custom_field import create_custom_fields

from possibleworks.finance.receipt_approval import APPROVERS_FIELD


def execute():
	create_custom_fields(
		{
			"Purchase Receipt": [
				{
					"fieldname": APPROVERS_FIELD,
					"label": "Receipt Approvers",
					"fieldtype": "Small Text",
					"insert_after": "posting_time",
					"read_only": 1,
					"no_copy": 1,
					"print_hide": 1,
					"description": "Set when the receipt is sent for approval: whoever raised the Material Request, or their reporting manager.",
				}
			]
		},
		update=True,
	)
