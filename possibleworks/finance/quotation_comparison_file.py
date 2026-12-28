# Copyright (c) 2026, Possibleworks and contributors
# For license information, please see license.txt

"""Keeps the AI supplier quotation comparison in the File Manager and attaches it to
the Purchase Orders raised from that RFQ.

pw-server-v3 generates the comparison (manual "AI Recommendation" button and the daily
due-tomorrow job) and hands the result to `save_recommendation_file`, which renders it
once and stores it as a private, unattached File in Home/AI Quotation Comparisons. The
Purchase Order hook then attaches the same content to the order (Frappe dedupes it by
content hash, so both File rows share one file on disk), so the PO carries the exact
comparison the buyer saw instead of a fresh AI answer.

The stored copy is deliberately NOT attached to the RFQ: with "Send Attached Files"
ticked, erpnext mails every RFQ attachment to every supplier, and this file lists all
suppliers' prices. File has no metadata field, so the RFQ is identified by the file
name prefix (see _file_prefix).
"""

import hashlib
import re

import frappe
from frappe.utils import cint, flt, fmt_money, format_date, format_datetime, getdate, now_datetime, strip_html

FOLDER_NAME = "AI Quotation Comparisons"
FOLDER = f"Home/{FOLDER_NAME}"
FILE_PREFIX = "AI-Quotation-Comparison"
TEMPLATE = "possibleworks/templates/finance/ai_quotation_comparison.html"

SCORE_LABELS = {
	"price": "Price",
	"delivery": "Delivery",
	"payment_terms": "Payment terms",
	"vendor_history": "Vendor history",
}


def _file_prefix(rfq):
	"""File-name prefix identifying one RFQ. The readable part is sanitised (an RFQ
	naming series may contain "/"), so a short hash of the real name keeps two RFQs
	that sanitise alike from matching each other."""
	readable = re.sub(r"[^A-Za-z0-9-]+", "-", rfq).strip("-")
	digest = hashlib.sha1(rfq.encode()).hexdigest()[:8]
	return f"{FILE_PREFIX}_{readable}_{digest}_"


def _comparison_files(rfq):
	"""Stored comparisons for this RFQ, newest first."""
	prefix = _file_prefix(rfq)
	files = frappe.get_all(
		"File",
		filters={"folder": FOLDER, "is_folder": 0, "file_name": ["like", f"{FILE_PREFIX}%"]},
		fields=["name", "file_name", "file_url", "is_private", "creation"],
		order_by="creation desc",
	)
	# LIKE treats "_" as a wildcard, so the exact prefix match happens here.
	return [f for f in files if f.file_name.startswith(prefix)]


def _ensure_folder():
	if not frappe.db.exists("File", FOLDER):
		frappe.get_doc(
			{"doctype": "File", "file_name": FOLDER_NAME, "is_folder": 1, "folder": "Home"}
		).insert(ignore_permissions=True, ignore_if_duplicate=True)


def _as_list(value):
	value = frappe.parse_json(value) if isinstance(value, str) else value
	return value if isinstance(value, list) else []


def _as_dict(value):
	value = frappe.parse_json(value) if isinstance(value, str) else value
	return value if isinstance(value, dict) else {}


def _build_context(rfq_doc, recommended, justification, scores, quotations, generated_by, source, generated_on):
	quotation_rows = []
	item_codes = []
	rates = {}
	for quotation in quotations:
		name = quotation.get("supplier_quotation")
		currency = quotation.get("currency")
		history = quotation.get("vendor_history") or {}
		items = quotation.get("items") or []
		lead_times = [cint(i.get("lead_time_days")) for i in items if i.get("lead_time_days") not in (None, "")]
		delivery_dates = sorted(getdate(i.get("expected_delivery_date")) for i in items if i.get("expected_delivery_date"))
		payment_terms = sorted({i.get("payment_terms") for i in items if i.get("payment_terms")})
		flags = [
			label
			for key, label in (
				("on_hold", "On hold"),
				("disabled", "Disabled"),
				("warn_rfqs", "Warn RFQs"),
				("prevent_rfqs", "Prevent RFQs"),
			)
			if cint(history.get(key))
		]
		quotation_rows.append(
			{
				"name": name,
				"supplier": quotation.get("supplier"),
				"grand_total": fmt_money(flt(quotation.get("grand_total")), currency=currency),
				"max_lead_time": max(lead_times) if lead_times else None,
				"latest_delivery": format_date(delivery_dates[-1]) if delivery_dates else None,
				"payment_terms": ", ".join(payment_terms),
				"scorecard_score": history.get("scorecard_score"),
				"invoice_count": cint(history.get("purchase_invoice_count")),
				"invoice_total": fmt_money(flt(history.get("purchase_invoice_total")), currency=currency),
				"flags": ", ".join(flags),
				"terms": strip_html(quotation.get("terms") or "").strip(),
				"is_recommended": name == recommended,
			}
		)
		for item in items:
			code = item.get("item_code")
			if code not in item_codes:
				item_codes.append(code)
			rates.setdefault(code, {}).setdefault(name, []).append(
				f"{fmt_money(flt(item.get('rate')), currency=currency)} x {flt(item.get('qty'))}"
			)

	item_rows = [
		{"item_code": code, "cells": [", ".join(rates[code].get(q["name"], [])) or "-" for q in quotation_rows]}
		for code in item_codes
	]
	recommended_row = next((q for q in quotation_rows if q["is_recommended"]), None)

	return {
		"rfq": rfq_doc.name,
		"company": rfq_doc.company,
		"schedule_date": format_date(rfq_doc.schedule_date) if rfq_doc.schedule_date else None,
		"generated_on": format_datetime(generated_on),
		"generated_by": generated_by or frappe.session.user,
		"source": source or "Manual",
		"recommended": recommended_row,
		"justification": justification or "",
		"scores": [
			{"label": SCORE_LABELS.get(key, key), "value": value} for key, value in scores.items()
		],
		"quotations": quotation_rows,
		"item_rows": item_rows,
	}


def _render(context):
	"""PDF when the host can render one; the HTML itself otherwise, so a host without
	wkhtmltopdf on PATH still keeps the comparison instead of losing it."""
	html = frappe.render_template(TEMPLATE, context)
	try:
		from frappe.utils.pdf import get_pdf

		return "pdf", get_pdf(html)
	except Exception:
		frappe.log_error(title="AI quotation comparison: PDF render failed, saving HTML")
		return "html", html.encode("utf-8")


@frappe.whitelist(methods=["POST"])
def save_recommendation_file(
	rfq,
	recommended_supplier_quotation,
	justification=None,
	scores=None,
	quotations=None,
	generated_by=None,
	source=None,
):
	"""Render one AI recommendation and store it in the File Manager. Older comparisons
	for the same RFQ are removed; a Purchase Order that already copied one keeps it,
	because Frappe only deletes the bytes once no File row points at them."""
	rfq_doc = frappe.get_doc("Request for Quotation", rfq)
	rfq_doc.check_permission("read")

	quotations = _as_list(quotations)
	scores = _as_dict(scores)
	quotation_names = {q.get("supplier_quotation") for q in quotations if isinstance(q, dict)}
	if recommended_supplier_quotation not in quotation_names:
		frappe.throw(
			f"Recommended quotation {recommended_supplier_quotation} is not one of the compared quotations."
		)
	quotations = [q for q in quotations if isinstance(q, dict)]

	generated_on = now_datetime()
	context = _build_context(
		rfq_doc,
		recommended_supplier_quotation,
		justification,
		scores,
		quotations,
		generated_by,
		source,
		generated_on,
	)
	extension, content = _render(context)

	previous = _comparison_files(rfq)
	_ensure_folder()
	file_doc = frappe.get_doc(
		{
			"doctype": "File",
			"file_name": f"{_file_prefix(rfq)}{generated_on.strftime('%Y%m%d-%H%M%S')}.{extension}",
			"folder": FOLDER,
			"is_private": 1,
			"content": content,
		}
	).insert(ignore_permissions=True)

	for old in previous:
		frappe.delete_doc("File", old.name, ignore_permissions=True)

	return {"file": file_doc.name, "file_name": file_doc.file_name, "file_url": file_doc.file_url}


def _rfqs_for_purchase_order(doc):
	"""RFQs behind a Purchase Order's rows: through the Supplier Quotation row, else
	(the React form clears the quotation link on a repriced row) through the Purchase
	Indent / Material Request row the RFQ was raised from."""
	rfqs = set()
	sq_items, sq_parents, indent_items, mr_items = set(), set(), set(), set()
	for row in doc.get("items") or []:
		if row.get("supplier_quotation_item"):
			sq_items.add(row.supplier_quotation_item)
		elif row.get("supplier_quotation"):
			sq_parents.add(row.supplier_quotation)
		elif row.get("purchase_indent_item"):
			indent_items.add(row.purchase_indent_item)
		elif row.get("material_request_item"):
			mr_items.add(row.material_request_item)

	if sq_items:
		rfqs.update(
			frappe.get_all(
				"Supplier Quotation Item",
				filters={"name": ["in", list(sq_items)], "request_for_quotation": ["is", "set"]},
				pluck="request_for_quotation",
			)
		)
	if sq_parents:
		rfqs.update(
			frappe.get_all(
				"Supplier Quotation Item",
				filters={"parent": ["in", list(sq_parents)], "request_for_quotation": ["is", "set"]},
				pluck="request_for_quotation",
			)
		)
	for fieldname, names in (("purchase_indent_item", indent_items), ("material_request_item", mr_items)):
		if names and frappe.get_meta("Request for Quotation Item").has_field(fieldname):
			rfq_items = frappe.get_all(
				"Request for Quotation Item",
				filters={fieldname: ["in", list(names)], "docstatus": 1},
				pluck="parent",
			)
			rfqs.update(rfq_items)
	return sorted(rfqs)


def attach_to_purchase_order(doc, method=None):
	"""Purchase Order after_insert / on_submit. Never raises: Purchase Order is an
	IMMEDIATE_SEND doctype, so the global observer commits right after this, and a
	missing comparison must never stop an order being saved."""
	# Frappe copies the original's attachments onto an amendment right after
	# after_insert; attaching here too would duplicate them. on_submit fills any gap.
	if method == "after_insert" and doc.get("amended_from"):
		return

	frappe.db.savepoint("pw_po_quotation_comparison")
	try:
		attached = frappe.get_all(
			"File",
			filters={"attached_to_doctype": doc.doctype, "attached_to_name": doc.name},
			pluck="file_name",
		)
		for rfq in _rfqs_for_purchase_order(doc):
			prefix = _file_prefix(rfq)
			if any((name or "").startswith(prefix) for name in attached):
				continue
			files = _comparison_files(rfq)
			if not files:
				continue
			# Passing the content, not the file_url: a new File naming an existing private
			# file_url must be readable by the session user, and the stored comparison is
			# not readable by a buyer. File.save_file matches the content hash and reuses the
			# stored bytes, so the order still shares the one file on disk.
			latest = files[0]
			frappe.get_doc(
				{
					"doctype": "File",
					"file_name": latest.file_name,
					"is_private": 1,
					"content": frappe.get_doc("File", latest.name).get_content(),
					"attached_to_doctype": doc.doctype,
					"attached_to_name": doc.name,
					"folder": "Home/Attachments",
				}
			).insert(ignore_permissions=True)
	except Exception:
		frappe.db.rollback(save_point="pw_po_quotation_comparison")
		frappe.log_error(title=f"AI quotation comparison: attach to {doc.name} failed")


QUOTATION_HEADER_FIELDS = ("supplier", "company", "currency")


@frappe.whitelist()
def get_pending_comparisons(items, header=None):
	"""Comparisons a new Purchase Order gets attached on its first save, so the form can
	show them before that save. items: the form's item rows (only their link fields are
	read). header: the form's supplier/company/currency. A row whose Supplier Quotation
	no longer matches them is left out: on save it either loses its quotation link (the
	React form's repriced-row rule) or the save is refused, so it never brings a
	comparison. Only RFQs the user can read are returned."""
	header = _as_dict(header)
	rows = [frappe._dict(row) for row in _as_list(items) if isinstance(row, dict)]

	quotations = {row.supplier_quotation for row in rows if row.get("supplier_quotation")}
	if quotations and header:
		matching = {
			q.name
			for q in frappe.get_all(
				"Supplier Quotation",
				filters={"name": ["in", list(quotations)]},
				fields=["name", *QUOTATION_HEADER_FIELDS],
			)
			if all((q.get(f) or "") == (header.get(f) or "") for f in QUOTATION_HEADER_FIELDS)
		}
		rows = [row for row in rows if not row.get("supplier_quotation") or row.supplier_quotation in matching]

	pending = []
	for rfq in _rfqs_for_purchase_order(frappe._dict(items=rows)):
		if not frappe.has_permission("Request for Quotation", "read", rfq):
			continue
		files = _comparison_files(rfq)
		if files:
			pending.append(
				{
					"rfq": rfq,
					"file_name": files[0].file_name,
					"file_size": frappe.db.get_value("File", files[0].name, "file_size"),
				}
			)
	return pending


@frappe.whitelist()
def download_comparison(rfq):
	"""The RFQ's latest stored comparison, for the preview on an unsaved Purchase Order.
	The stored file is private to whoever saved it, so it is served here to anyone who
	can read the RFQ."""
	frappe.has_permission("Request for Quotation", "read", rfq, throw=True)
	files = _comparison_files(rfq)
	if not files:
		raise frappe.DoesNotExistError(frappe._("No AI quotation comparison is stored for {0}.").format(rfq))
	file = frappe.get_doc("File", files[0].name)
	frappe.local.response.filename = file.file_name
	frappe.local.response.filecontent = file.get_content()
	frappe.local.response.type = "download"
