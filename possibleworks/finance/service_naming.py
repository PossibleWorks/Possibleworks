# Copyright (c) 2026, Possibleworks and contributors
# For license information, please see license.txt

"""Routes a Service-purpose document onto its own naming series.

`material_request_type` travels down the buying chain under the same fieldname at every
stage -- Material Request's own field, mirrored as a same-named Custom Field on Purchase
Indent, Purchase Order and Purchase Receipt -- specifically so `frappe.model.mapper`'s
default same-fieldname copying carries it across every mapper (direct or via an indent)
with no field_map changes anywhere. This hook is the one place that reads it.
"""

import frappe
from frappe.model.naming import parse_naming_series

SERVICE_NAMING_SERIES = {
	"Material Request": "MAT-SR-.YYYY.-",
	"Purchase Indent": "SER-IND-.YYYY.-",
	"Purchase Order": "WO-.YYYY.-",
	"Purchase Receipt": "SRN-.YYYY.-",
}


def set_service_naming_series(doc, method=None):
	"""Only a Service purpose is redirected -- every other purpose (including the
	default "Purchase") keeps the doctype's existing naming series untouched.
	"""
	if doc.get("material_request_type") == "Service":
		doc.naming_series = SERVICE_NAMING_SERIES[doc.doctype]


# GST caps the number of an outward supply document at 16 characters; india_compliance
# refuses to save a longer Sales Invoice, and the e-way bill portal a longer Delivery Note.
GST_NUMBERED_DOCTYPES = ("Sales Invoice", "Delivery Note")
GST_NUMBER_LIMIT = 16


def add_company_abbreviation(doc, method=None):
	"""Start the ID with the company's abbreviation, e.g. GVS-MAT-MR-2026-00001. The counter
	belongs to the whole prefix, so every company also gets a number sequence of its own.

	Runs after set_service_naming_series. The abbreviation goes in as erpnext's ABBR variable
	rather than as text, which would be misread if it had a "." or matched a date code.
	"""
	series = doc.get("naming_series")
	if not series or "ABBR" in series.split("."):
		return
	_fetch_company(doc)
	# Without a company ABBR would silently use the default company's.
	if not doc.get("company"):
		return
	with_company = f".ABBR.-{series}"
	if not _breaks_gst_limit(doc, series, with_company):
		doc.naming_series = with_company


def _fetch_company(doc):
	"""Bank Transaction and Expense Claim take their company from the bank account or employee,
	but frappe only does that after the ID is made."""
	df = doc.meta.get_field("company")
	if not df.fetch_from or (df.fetch_if_empty and doc.get("company")):
		return
	link, source = df.fetch_from.split(".")
	if doc.get(link):
		doc.company = (
			frappe.db.get_value(doc.meta.get_field(link).options, doc.get(link), source) or doc.get("company")
		)


def _breaks_gst_limit(doc, series, with_company):
	"""True when only the abbreviation takes a GST-registered company's number over the limit."""
	if doc.doctype not in GST_NUMBERED_DOCTYPES or not _is_gst_registered(doc.company):
		return False
	return _id_length(doc, series) <= GST_NUMBER_LIMIT < _id_length(doc, with_company)


def _is_gst_registered(company):
	"""The GSTIN can be on the company or only on its address, which is where an invoice reads it."""
	if not frappe.get_meta("Company").has_field("gstin"):
		return False
	return bool(
		frappe.get_cached_value("Company", company, "gstin")
		or frappe.get_all(
			"Address",
			filters=[
				["Dynamic Link", "link_doctype", "=", "Company"],
				["Dynamic Link", "link_name", "=", company],
				["gstin", "is", "set"],
			],
			limit=1,
		)
	)


def _id_length(doc, series):
	series = series if "#" in series else f"{series}.#####"
	return len(parse_naming_series(series, doc=doc, number_generator=lambda _prefix, digits: "0" * digits))
