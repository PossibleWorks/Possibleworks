# Copyright (c) 2026, Possibleworks and contributors
# For license information, please see license.txt

"""Create a contract, blank or from a template. Frappe checks permissions on insert (the contract hooks)."""

import frappe
from frappe import _
from frappe.utils import validate_email_address

from possibleworks.contracts import contacts, pdf_source
from possibleworks.contracts.access import CONTRACT, TEMPLATE, require_contracts_role
from possibleworks.contracts.attachments import FILE, file_bytes
from possibleworks.contracts.sanitize import is_file_url, sanitize
from possibleworks.contracts.templates import CHILD_FIELDS, template_dict
from possibleworks.contracts.types import PARTY_KEYS, Access

ACCESS_LEVELS = ("View", "Fill", "Edit", "Full")
PERSON_KEYS = ("user", "email", "full_name", "mobile")
# A participant takes these from the role it fills.
ROLE_KEYS = ("party_key", "is_signer", "sign_order", "signature_method")


def participant_row(data, roles: dict) -> dict:
	"""One validated participant row; only allowlisted keys are read."""
	if not isinstance(data, dict):
		frappe.throw(_("Each participant must be an object."))
	access: Access | None = data.get("access")
	if access not in ACCESS_LEVELS:
		frappe.throw(_("Participant access must be one of {0}.").format(", ".join(ACCESS_LEVELS)))
	row = {"access": access, **{k: data[k] for k in PERSON_KEYS if data.get(k)}}
	# A user row is checked (enabled staff) by the contract's validate.
	if not row.get("user"):
		if not (row.get("email") and row.get("full_name")):
			frappe.throw(_("A participant needs a user, or an email and a full name."))
		validate_email_address(row["email"], throw=True)
		if data.get("save_contact"):  # "Save as contact" in the person picker
			require_contracts_role()
			contacts.save(row)
	if data.get("role_key"):
		role = roles.get(data["role_key"])
		if not role:
			frappe.throw(_("Unknown role {0}.").format(data["role_key"]))
		row.update(role_key=role.role_key, **{k: role.get(k) for k in ROLE_KEYS})
	if row.get("user") and row.get("is_signer"):  # a staff signer: their signing details fill what was not sent
		row = {**contacts.staff_prefill(row["user"]), **row}
	return row


def _create(values: dict, participants: list[dict]) -> str:
	doc = frappe.get_doc({"doctype": CONTRACT, **values})
	roles = {r.role_key: r for r in doc.roles}
	for p in participants or []:
		doc.append("participants", participant_row(p, roles))
	doc.insert()
	return doc.name


def create_from_template(template: str, space: str, title: str, participants: list[dict]) -> str:
	"""Copy the template's body, parties, roles, fields and access; later template edits never reach the contract."""
	tpl = frappe.get_doc(TEMPLATE, template)
	tpl.check_permission("read")
	src = template_dict(tpl)
	return _create({
		"title": title, "space": space, "template": tpl.name,
		"body_html": sanitize(src["body_html"] or ""),
		"reminder_every_days": src["reminder_every_days"],
		**{t: src[t] for t in CHILD_FIELDS},
	}, participants)


def create_blank(space: str, title: str) -> str:
	return _create({"title": title, "space": space}, [])


def create_from_pdf(space: str, title: str, file_url: str, user: str) -> str:
	"""Sign a PDF: a blank contract whose text is a PDF the user uploaded (private, theirs, not yet attached).
	Signers are added on the contract page as for a blank contract; the File moves onto the contract."""
	# Locked, so two calls with the same upload can't both find it unattached and make two contracts.
	found = is_file_url(file_url) and frappe.db.get_value(FILE, {"file_url": file_url, "owner": user, "is_private": 1,
		"attached_to_name": ("is", "not set")}, "name", for_update=True)
	if not found:
		frappe.throw(_("Upload the PDF first."), frappe.PermissionError)
	pdf_source.page_count(file_bytes(found)[1])
	name = create_blank(space, title)  # the insert checks Manage contracts on the space
	# source_pdf is locked for client saves (access.LOCKED_CONTRACT_KEYS), so it is set here, after the checked insert.
	frappe.db.set_value(CONTRACT, name, "source_pdf", file_url)
	frappe.db.set_value(FILE, found, {"attached_to_doctype": CONTRACT, "attached_to_name": name,
		"attached_to_field": "source_pdf"})
	return name


# A contract's own rows hold more than a template's: party details and filled values.
COPY_EXTRA = {"parties": PARTY_KEYS, "fields": ("value",)}


def create_from_contract(src, title: str, body_html: str) -> str:
	"""A new Draft in the same space, owned by the caller, with the source's definition and values. Participants go
	through participant_row, so status, signatures, tokens and codes are never copied."""
	rows = {t: [{k: r.get(k) for k in dict.fromkeys(keys + COPY_EXTRA.get(t, ()))} for r in src.get(t)]
		for t, keys in CHILD_FIELDS.items()}
	people = [{k: p.get(k) for k in (*PERSON_KEYS, "access", "role_key")} for p in src.participants]
	return _create({
		"title": title, "space": src.space, "template": src.template, "body_html": sanitize(body_html),
		"reminder_every_days": src.reminder_every_days, **rows,
	}, people)
