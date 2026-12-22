# Copyright (c) 2026, Possibleworks and contributors
# For license information, please see license.txt

"""Contract status before sending: Draft, Waiting for approval, Ready. Blocking approvals decide it.
Sent and later statuses belong to the signing flows and are never changed here."""

import frappe
from frappe import _
from frappe.utils import cint

from possibleworks.contracts import activity, notify
from possibleworks.contracts.access import CONTRACT, TASK, require_contract_permission, row_signature
from possibleworks.contracts.types import Actor

FINAL = ("Sent", "Completed", "Declined", "Expired")
# What a signer agrees to: the text, the values, the parties and who signs in which order.
PARTY_KEYS = ("party_key", "label", "party_type", "legal_name", "address", "registration_no", "referred_as")
SIGNER_KEYS = ("user", "email", "full_name", "role_key", "party_key", "sign_order", "signature_method")
VALUE_KEYS = ("field_key", "value")


def _approvals(name: str, **filters) -> list:
	return frappe.get_all(TASK, filters={"possibleworks_contract": name, "task_type": "Approval", **filters},
		fields=["name", "assignee", "status"])


def _next_status(doc) -> str:
	"""Draft stays Draft until submitted; a rejected blocking approval sends it back; otherwise Ready once all are approved."""
	blocking = [t.status for t in _approvals(doc.name, blocks_signing=1)]
	if doc.status == "Draft" or "Rejected" in blocking:
		return "Draft"
	return "Ready" if all(s == "Approved" for s in blocking) else "Waiting for approval"


def _reopen(tasks) -> None:
	# A sanctioned server write (the task controller refuses any other save).
	for t in tasks:
		frappe.db.set_value(TASK, t.name, "status", "Open")


def recompute(doc) -> None:
	"""Set the status from the tasks and save the contract if it changed (a server flow; callers checked access)."""
	if doc.status in FINAL:
		return
	new = _next_status(doc)
	if new != doc.status:
		doc.status = new
		doc.save(ignore_permissions=True)


def content_changed(before, doc) -> bool:
	"""Body, values, parties or signers differ. Sharing (non-signer rows) does not count."""
	signers = lambda d: row_signature([p for p in d.participants if cint(p.is_signer)], SIGNER_KEYS)
	return ((before.body_html or "") != (doc.body_html or "")
		or row_signature(before.fields, VALUE_KEYS) != row_signature(doc.fields, VALUE_KEYS)
		or row_signature(before.parties, PARTY_KEYS) != row_signature(doc.parties, PARTY_KEYS)
		or signers(before) != signers(doc))


def on_content_change(doc) -> None:
	"""Called from the contract's validate when content_changed: approved blocking approvals reopen and the
	status follows (saved with the contract itself)."""
	if doc.status in FINAL:
		return
	actor = doc.flags.contract_actor or Actor(user=frappe.session.user)
	approved = _approvals(doc.name, blocks_signing=1, status="Approved")
	_reopen(approved)
	for t in approved:
		activity.log(doc.name, "Approval requested", actor, {"task": t.name, "reason": "Content changed"})
	doc.status = _next_status(doc)


def request_approval(doc, tasks, actor: Actor) -> list[dict]:
	"""Log the request and tell each approver (email and in-app)."""
	items = []
	for t in tasks:
		activity.log(doc.name, "Approval requested", actor, {"task": t.name})
		items += notify.to_staff(t.assignee, "approval_request", doc, actor.user)
	return items


def submit_for_approval(name: str, actor: Actor) -> dict:
	"""Edit or Full, Draft only. Rejected approvals are asked again; with no open blocking approval the contract is Ready."""
	require_contract_permission(name, "write", actor.user)
	doc = frappe.get_doc(CONTRACT, name, for_update=True)
	if doc.status != "Draft":
		frappe.throw(_("Only a draft contract can be submitted for approval."))
	_reopen(_approvals(name, status="Rejected"))
	doc.status = "Waiting for approval"
	doc.status = _next_status(doc)
	doc.flags.contract_actor = actor
	doc.save(ignore_permissions=True)
	return {"status": doc.status, "notify": request_approval(doc, _approvals(name, status="Open"), actor)}
