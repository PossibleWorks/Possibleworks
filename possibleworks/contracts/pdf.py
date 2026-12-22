# Copyright (c) 2026, Possibleworks and contributors
# For license information, please see license.txt

"""The signed copy of a completed contract: one private PDF File per contract, attached as signed_pdf."""

import hashlib

import frappe
from frappe.utils.pdf import get_pdf

from possibleworks.contracts.access import CONTRACT
from possibleworks.contracts.sending import full_text

FILE = "File"
FIELD = "signed_pdf"


def finalize(doc) -> str:
	"""Render the whole text (every value, nothing hidden) with wkhtmltopdf and attach it as a private File; returns
	its url. Idempotent: a contract that already has its signed copy gets the same one back."""
	existing = frappe.db.get_value(FILE, {"attached_to_doctype": CONTRACT, "attached_to_name": doc.name,
		"attached_to_field": FIELD}, "file_url")
	if existing:
		return existing
	content = get_pdf(full_text(doc))
	f = frappe.get_doc({"doctype": FILE, "file_name": f"{doc.name}.pdf", "attached_to_doctype": CONTRACT,
		"attached_to_name": doc.name, "attached_to_field": FIELD, "is_private": 1, "content": content})
	# shortcut: if something fails after this insert the transaction rolls back but the file stays on disk as an
	# orphan; upgrade to a cleanup (or write after commit) if failures here become common.
	f.insert(ignore_permissions=True)  # a server flow: the last signature was checked by the caller
	doc.signed_pdf, doc.pdf_hash = f.file_url, hashlib.sha256(content).hexdigest()
	frappe.db.set_value(CONTRACT, doc.name, {FIELD: doc.signed_pdf, "pdf_hash": doc.pdf_hash})
	return doc.signed_pdf


def retry(name: str) -> None:
	"""Background job after finalize failed at the last signature (the signature itself was already saved)."""
	finalize(frappe.get_doc(CONTRACT, name, for_update=True))
