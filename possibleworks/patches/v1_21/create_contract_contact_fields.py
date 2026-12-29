# Copyright (c) 2026, Possibleworks and contributors
# For license information, please see license.txt

"""Contracts' own fields on Frappe Contact (contracts/contacts.py):

- pw_contracts_contact: set on the outside signers Contracts saves. The Contracts address book reads and writes only
  these, so ERPNext customer, supplier and lead contacts are never shown to Contracts users or changed by them.
- pw_signing_name: a staff user's signing name on their own Contact. Frappe's User.on_update copies the User's name
  onto first/last name, so the signing name can't live there.
"""

from frappe.custom.doctype.custom_field.custom_field import create_custom_fields


def execute():
	create_custom_fields(
		{
			"Contact": [
				{
					"fieldname": "pw_contracts_contact",
					"label": "Contracts Contact",
					"fieldtype": "Check",
					"insert_after": "user",
					"read_only": 1,
					"hidden": 1,
					"no_copy": 1,
					"print_hide": 1,
				},
				{
					"fieldname": "pw_signing_name",
					"label": "Signing Name",
					"fieldtype": "Data",
					"insert_after": "pw_contracts_contact",
					"hidden": 1,
					"print_hide": 1,
				},
			],
		},
		update=True,
	)
