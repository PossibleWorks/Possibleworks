# Copyright (c) 2026, Possibleworks and contributors
# For license information, please see license.txt

"""Saving the contract page's draft: text, title, parties and people in one normal, permissioned save, so the
contract's validate (access, definition, approvals) and on_update (versions) rules all apply."""

import frappe
from frappe import _
from frappe.utils import get_datetime, get_fullname

from possibleworks.contracts.access import CONTRACT, EDITABLE_STATUSES
from possibleworks.contracts.creation import PERSON_KEYS, ROLE_KEYS, participant_row
from possibleworks.contracts.sanitize import sanitize
from possibleworks.contracts.types import PARTY_KEYS, Actor, StaleDraftError

# What a sent participant row may change; locked (status, signing, token) columns are never copied from the client.
EDITABLE_PARTICIPANT_KEYS = (*PERSON_KEYS, "access", "role_key", *ROLE_KEYS)


def _dicts(value, what: str) -> list[dict]:
	if not isinstance(value, list) or not all(isinstance(v, dict) for v in value):
		frappe.throw(_("{0} must be a list of objects.").format(what))
	return value


def _set_participants(doc, people: list[dict]) -> None:
	"""A row sent with a stored row's name updates that row; one without is added; a stored row not sent is removed.
	Who may do this (Full) and which rows can't go (signed) is decided by the contract's validate."""
	roles = {r.role_key: r for r in doc.roles}
	stored = {p.name: p for p in doc.participants}
	rows = []
	for data in people:
		clean = participant_row(data, roles)
		row = stored.get(data.get("name"))
		if row is None:
			rows.append(clean)
			continue
		for k in EDITABLE_PARTICIPANT_KEYS:
			row.set(k, clean.get(k))
		rows.append(row)
	doc.set("participants", rows)
	for i, row in enumerate(doc.participants, 1):
		row.idx = i


def save_draft(name: str, actor: Actor, body_html: str, modified: str, title: str | None = None,
		parties: list | None = None, participants: list | None = None, private_note: str | None = None) -> dict:
	"""Save as the caller (write = Edit; people changes need Full). `modified` is the copy the caller loaded:
	a newer stored copy raises StaleDraftError (409). Returns the new modified, the stored body and any re-approval notify items."""
	try:
		get_datetime(modified)
	except Exception:
		modified = None
	if not modified:
		frappe.throw(_("modified must be the timestamp of the copy you loaded."))
	doc = frappe.get_doc(CONTRACT, name)
	if doc.status not in EDITABLE_STATUSES:  # the stored status: sending locks the text
		frappe.throw(_("A {0} contract can no longer be edited.").format(doc.status.lower()))
	doc.modified = modified  # Frappe's own check_if_latest compares this with the stored copy
	doc.body_html = sanitize(body_html)
	if title is not None:
		doc.title = title
	if parties is not None:
		doc.set("parties", [{k: p.get(k) for k in PARTY_KEYS} for p in _dicts(parties, "parties")])
	if participants is not None:
		_set_participants(doc, _dicts(participants, "participants"))
	if private_note is not None:
		if doc.owner != actor.user:
			frappe.throw(_("Only the owner can change the private note."), frappe.PermissionError)
		doc.private_note = private_note
	doc.flags.contract_actor = actor
	try:
		doc.save()
	except frappe.TimestampMismatchError:
		frappe.clear_last_message()  # Frappe's generic "has been modified" message; ours replaces it
		by = get_fullname(frappe.db.get_value(CONTRACT, name, "modified_by"))
		frappe.throw(_("{0} saved a newer version. Reload to continue.").format(by), StaleDraftError)
	# body_html is the cleaned copy as stored, so the page can tell its own save from someone else's.
	return {"modified": str(doc.modified), "body_html": doc.body_html, "status": doc.status, "notify": doc.flags.notify or []}
