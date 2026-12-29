# Copyright (c) 2026, Possibleworks and contributors
# For license information, please see license.txt

"""The uploaded PDF of a "Sign a PDF" contract: checking it on upload and appending pages to it (pypdf).
Kept apart from pdf.py so creation can use it without pulling in rendering."""

import io

import frappe
from frappe import _
from pypdf import PdfReader, PdfWriter


def page_count(content: bytes | None) -> int:
	"""Pages of an uploaded PDF; refuses anything that isn't a readable, unencrypted PDF with pages."""
	if not content or not content.startswith(b"%PDF"):
		frappe.throw(_("Upload a PDF file."))
	try:
		reader = PdfReader(io.BytesIO(content))
		encrypted = reader.is_encrypted
		pages = 0 if encrypted else len(reader.pages)
	except Exception:
		frappe.throw(_("This PDF can't be read. Upload another copy."))
	if encrypted:
		frappe.throw(_("Remove the password from this PDF and upload it again."))
	if not pages:
		frappe.throw(_("This PDF has no pages."))
	return pages


def merge(*parts: bytes) -> bytes:
	"""The pages of each PDF in turn, as one PDF."""
	writer = PdfWriter()
	for part in parts:
		writer.append(io.BytesIO(part))
	out = io.BytesIO()
	writer.write(out)
	return out.getvalue()
