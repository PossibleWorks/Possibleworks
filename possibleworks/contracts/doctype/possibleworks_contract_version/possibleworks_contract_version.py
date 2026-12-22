# Copyright (c) 2026, Possibleworks and contributors
# For license information, please see license.txt

import frappe

from possibleworks.contracts.append_only import AppendOnly


class PossibleworksContractVersion(AppendOnly):
	pass


def on_doctype_update():
	"""Runs on migrate: one version_no per contract."""
	frappe.db.add_unique("Possibleworks Contract Version", ("possibleworks_contract", "version_no"), "unique_contract_version_no")
