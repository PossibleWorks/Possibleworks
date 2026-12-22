# Copyright (c) 2026, Possibleworks and contributors
# For license information, please see license.txt

"""Contract PDFs: the signed copy of a completed contract (one private File, attached as signed_pdf, with an audit
page) and a Draft preview before then. "Sign a PDF" contracts keep the uploaded pages and get the signature and audit
page appended (pypdf). Rendering stays in render.py; this module only lays the result out and prints it."""

import base64
import hashlib
import mimetypes

import frappe
from bs4 import BeautifulSoup
from frappe import _
from frappe.utils import cint, format_datetime, get_fullname, now_datetime
from frappe.utils.pdf import get_pdf

from possibleworks.contracts import activity, attachments, pdf_source
from possibleworks.contracts.access import CONTRACT, field_access, require_contract_permission
from possibleworks.contracts.render import render
from possibleworks.contracts.render_inputs import build_render_inputs, render_visible
from possibleworks.contracts.sending import full_text, mask_mobile, who
from possibleworks.contracts.types import Actor

FILE = "File"
FIELD = "signed_pdf"
PAGE = "possibleworks/contracts/templates/contract_pdf.html"
AUDIT = "possibleworks/contracts/templates/audit_page.html"
OPTIONS = {"page-size": "A4", "margin-top": "15mm", "margin-bottom": "15mm"}
SIGNATURE_PAGE = '<h2>Signatures</h2><div data-block="signatures"></div>'  # appended to an uploaded PDF


# The signed copy

def finalize(doc) -> str | None:
	"""The signed copy of a Completed contract as a private File; sets signed_pdf and pdf_hash and returns the url.
	Idempotent. If it fails the contract stays Completed: the error is logged, "PDF failed" goes to the history,
	finalize_job retries after commit, and None is returned."""
	# One copy for everyone is safe: definition._check_text_fields refuses a text that uses a field hidden from any role.
	frappe.db.savepoint(FIELD)
	try:
		return _save(doc)
	except Exception:
		frappe.db.rollback(save_point=FIELD)
		frappe.log_error(f"Signed PDF failed for {doc.name}")
		activity.log(doc.name, "PDF failed", Actor())
		frappe.enqueue("possibleworks.contracts.pdf.finalize_job", name=doc.name, enqueue_after_commit=True)
		return None


def finalize_job(name: str) -> None:
	"""Background retry after finalize failed; a failure here stays in the job log (no endless re-queue)."""
	_save(frappe.get_doc(CONTRACT, name, for_update=True))


def _save(doc) -> str:
	existing = doc.signed_pdf or frappe.db.get_value(FILE, {"attached_to_doctype": CONTRACT, "attached_to_name": doc.name,
		"attached_to_field": FIELD}, "file_url")
	if existing:
		return existing
	content = _signed_copy(doc)
	f = frappe.get_doc({"doctype": FILE, "file_name": f"{doc.name}.pdf", "attached_to_doctype": CONTRACT,
		"attached_to_name": doc.name, "attached_to_field": FIELD, "is_private": 1, "content": content})
	# shortcut: if something fails after this insert the transaction rolls back but the file stays on disk as an
	# orphan; upgrade to a cleanup (or write after commit) if failures here become common.
	f.insert(ignore_permissions=True)  # a server flow: the last signature was checked by the caller
	doc.signed_pdf, doc.pdf_hash = f.file_url, hashlib.sha256(content).hexdigest()
	frappe.db.set_value(CONTRACT, doc.name, {FIELD: doc.signed_pdf, "pdf_hash": doc.pdf_hash})
	return doc.signed_pdf


def _signed_copy(doc) -> bytes:
	if doc.source_pdf:
		return _append_to_source(doc, _print(_page(doc, _signature_page(doc), audit=_audit_html(doc))))
	return _print(contract_html(doc))


def contract_html(doc) -> str:
	"""The signed copy's HTML, images inlined (what finalize prints for a contract with a body)."""
	return _page(doc, full_text(doc, signed=True), audit=_audit_html(doc), audit_new_page=True)


# Draft preview and download

def download(name: str, user: str) -> tuple[str, bytes]:
	"""(file name, bytes) for someone who can read the contract: the signed copy once Completed, before that a
	watermarked preview rendered for this user (fields hidden from them left out, no audit page)."""
	doc = _readable(name, user)
	_log_download(doc, user, "pdf")
	if doc.status == "Completed":
		found = doc.signed_pdf and attachments.find_contract_file(name, doc.signed_pdf)
		if not found:
			frappe.throw(_("The signed copy isn't ready yet."))
		return f"{name}.pdf", attachments.file_bytes(found)[1]
	mark = _("Draft") if doc.status == "Draft" else _("Not signed")
	if doc.source_pdf:
		content = _append_to_source(doc, _print(_page(doc, _signature_page(doc), watermark=mark)))
	else:
		content = _print(_page(doc, _visible_body(doc, user), watermark=mark))
	return f"{name}-draft.pdf", content


def export_html(name: str, user: str) -> str:
	"""The contract as one self-contained HTML page (layout CSS inline, images as data URIs) for the Word export,
	rendered for this user exactly like the draft preview: fields hidden from them left out. No watermark."""
	doc = _readable(name, user)
	if doc.source_pdf:
		frappe.throw(_("An uploaded PDF can't be exported to Word."))
	_log_download(doc, user, "docx")
	return _page(doc, _visible_body(doc, user))


def _readable(name: str, user: str):
	require_contract_permission(name, "read", user)
	return frappe.get_doc(CONTRACT, name)


def _visible_body(doc, user: str) -> str:
	return render_visible(doc, field_access(doc, Actor(user=user)), signed=True)[1]


def _log_download(doc, user: str, fmt: str) -> None:
	activity.log(doc.name, "Downloaded", Actor(user=user), {"format": fmt})
	frappe.local.flags.commit = True  # Frappe commits a GET only when asked


# Sign a PDF

def _append_to_source(doc, appended: bytes) -> bytes:
	return pdf_source.merge(attachments.read_contract_file(doc.name, doc.source_pdf)[1], appended)


def _signature_page(doc) -> str:
	return render(SIGNATURE_PAGE, **build_render_inputs(doc, signed=True))


# Layout

def _print(html: str) -> bytes:
	return get_pdf(html, options=dict(OPTIONS))  # get_pdf adds to the options it is given


def _page(doc, body: str, audit: str | None = None, audit_new_page: bool = False, watermark: str | None = None) -> str:
	html = frappe.render_template(PAGE, {"body": body, "audit": audit, "audit_new_page": audit_new_page,
		"watermark": watermark})
	return _inline_images(html, doc.name)


def _inline_images(html: str, name: str) -> str:
	"""Every image as a data URI, so the PDF never depends on wkhtmltopdf fetching over HTTP (background jobs have no
	session, and get_pdf disables local file access). Only this contract's files and the company logo are read; any
	other image is dropped."""
	soup = BeautifulSoup(html, "html.parser")
	for img in soup.find_all("img"):
		found = attachments.find_contract_file(name, img.get("src"))
		filename, content = attachments.file_bytes(found) if found else (None, None)
		mime = filename and mimetypes.guess_type(filename)[0]
		if mime and mime.startswith("image/"):
			img["src"] = f"data:{mime};base64,{base64.b64encode(content).decode()}"
		else:
			img.decompose()
	return str(soup)


def _audit_html(doc) -> str:
	"""Who signed what, from where, and the contract's history. IPs are what pw-server reported."""
	names = {p.name: who(p) for p in doc.participants}
	signers = [{
		"name": who(p), "email": p.email or (p.user and frappe.db.get_value("User", p.user, "email")),
		"mobile": mask_mobile(p.mobile), "method": p.signature_method or "Click", "status": p.status,
		"signed_on": p.signed_on and format_datetime(p.signed_on), "ip": p.signed_ip, "user_agent": p.user_agent,
		"hash": p.signed_content_hash,
	} for p in doc.participants if cint(p.is_signer)]
	history = [{"time": format_datetime(r.occurred_on), "action": r.action,
		"actor": names.get(r.participant, r.participant) if r.participant else (get_fullname(r.user) if r.user else "PossibleWorks")}
		# A staff member opening the contract is not part of the signing record; a signer opening their link is.
		for r in activity.history(doc.name) if not (r.action == "Viewed" and not r.participant)]
	contract = {"name": doc.name, "title": doc.title, "content_hash": doc.content_hash,
		"completed_on": doc.completed_on and format_datetime(doc.completed_on)}
	return frappe.render_template(AUDIT, {"contract": contract, "signers": signers, "activity": history,
		"generated_on": format_datetime(now_datetime())})
