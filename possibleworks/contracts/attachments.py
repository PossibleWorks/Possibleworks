# Copyright (c) 2026, Possibleworks and contributors
# For license information, please see license.txt

"""Files attached to a contract: always private, written with Edit on the contract, read with read on it."""

import frappe
from frappe import _

from possibleworks.contracts.access import CONTRACT, require_contract_permission
from possibleworks.contracts.render_inputs import company_logo_url
from possibleworks.contracts.sanitize import is_file_url

MAX_BYTES = 20 * 1024 * 1024  # same limit pw-server applies before forwarding
FILE = "File"


def attach(name: str, filename: str, content: bytes | None, user: str) -> dict:
	"""Save one private File attached to the contract. Access is checked here, not left to upload_file."""
	require_contract_permission(name, "write", user)
	if not content or not filename:
		frappe.throw(_("Choose a file to attach."))
	if len(content) > MAX_BYTES:
		frappe.throw(_("Files can be at most 20 MB."))
	f = frappe.get_doc({"doctype": FILE, "file_name": filename, "attached_to_doctype": CONTRACT,
		"attached_to_name": name, "is_private": 1, "content": content})
	f.save(ignore_permissions=True)  # contract write access checked above
	return {"name": f.name, "file_url": f.file_url, "file_name": f.file_name}


def list_attachments(name: str, user: str) -> list[dict]:
	require_contract_permission(name, "read", user)
	return frappe.get_all(FILE, filters={"attached_to_doctype": CONTRACT, "attached_to_name": name},
		fields=["name", "file_name", "file_url", "file_size", "owner", "creation"], order_by="creation asc")


def read_file(file_url: str, user: str) -> tuple[str, bytes]:
	"""(file name, bytes) of a file attached to a contract the user can read. Unknown, unattached and
	forbidden files all get the same PermissionError, so a reply never reveals that a file exists."""
	return _read(file_url, lambda contract: frappe.has_permission(CONTRACT, "read", contract, user=user))


def read_contract_file(name: str, file_url: str) -> tuple[str, bytes]:
	"""read_file for a signer, who holds a link to contract `name` only: files attached to it (and the logo)."""
	return _read(file_url, lambda contract: contract == name)


def find_contract_file(name: str, file_url: str) -> str | None:
	"""The File behind a url in contract `name` (attached to it, or the company logo), or None. Never throws."""
	return _find(file_url, lambda contract: contract == name)


def _find(file_url: str, may_read) -> str | None:
	if not is_file_url(file_url):
		return None
	if file_url == company_logo_url():  # the logo block's image: shown on every contract
		if logo := frappe.db.get_value(FILE, {"file_url": file_url, "is_private": 0}):
			return logo
	for f in frappe.get_all(FILE, filters={"file_url": file_url, "attached_to_doctype": CONTRACT},
			fields=["name", "attached_to_name"]):
		if frappe.db.exists(CONTRACT, f.attached_to_name) and may_read(f.attached_to_name):
			return f.name
	return None


def _read(file_url: str, may_read) -> tuple[str, bytes]:
	if found := _find(file_url, may_read):
		return file_bytes(found)
	frappe.throw(_("Not permitted."), frappe.PermissionError)


def file_bytes(file_name: str) -> tuple[str, bytes]:
	"""(file name, raw bytes) of a File, after Frappe's own path check."""
	doc = frappe.get_doc(FILE, file_name)
	doc.validate_file_path()
	# Raw bytes: get_content() would decode text files to str.
	with open(doc.get_full_path(), "rb") as fh:
		return doc.file_name, fh.read()
