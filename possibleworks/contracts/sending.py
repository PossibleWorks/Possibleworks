# Copyright (c) 2026, Possibleworks and contributors
# For license information, please see license.txt

"""Send for signing, withdraw and resend: the only writer of signing links. Raw tokens exist only in memory and in
the notify items pw-server emails; the participant row keeps the SHA-256 hash."""

import hashlib

import frappe
from frappe import _
from frappe.utils import add_days, cint, get_datetime, get_fullname, now_datetime, today

from possibleworks.contracts import activity, attachments, notify, status, versions
from possibleworks.contracts.access import (CONTRACT, EDITABLE_STATUSES, PARTICIPANT, SENDABLE_STATUSES, TEMPLATE,
	require_contract_permission, unfilled_required)
from possibleworks.contracts.definition import check_signing_order
from possibleworks.contracts.participants import E164
from possibleworks.contracts.render import render
from possibleworks.contracts.render_inputs import build_render_inputs, printed_body
from possibleworks.contracts.turns import current_turn
from possibleworks.contracts.types import Actor
from possibleworks.utils.tokens import new_token

DEFAULT_VALID_FOR_DAYS = 30  # the template's own default, for a contract without a template
# Cleared on withdraw. token_hash stays, so an old link answers "withdrawn" instead of "invalid".
SIGNING_FIELDS = ("status", "signed_on", "signed_ip", "user_agent", "signature_file", "signed_content_hash",
	"otp_hash", "otp_expires_on", "otp_attempts")
# A link's delivery state; cleared whenever links are withdrawn or issued again.
LINK_FIELDS = ("token_expires_on", "link_sent_on", "last_reminded_on")


def default_message(doc) -> str | None:
	"""What signers are told: the message this contract was last sent with, else the template's. Later turns, resent
	links and the send form all read it here, so every signer gets the same words."""
	if doc.get("sign_message"):
		return doc.sign_message
	return frappe.db.get_value(TEMPLATE, doc.template, "default_message") if doc.template else None


def _load(name: str, actor: Actor):
	"""The contract locked for this flow; Edit or Full (as stored) needed."""
	doc = frappe.get_doc(CONTRACT, name, for_update=True)
	require_contract_permission(name, "write", actor.user)
	return doc


def _save(doc, actor: Actor) -> None:
	doc.flags.contract_actor = actor
	doc.save(ignore_permissions=True)  # a server flow: the caller's access was checked in _load


def who(row) -> str:
	"""A participant as history and messages name them."""
	return row.full_name or (row.user and get_fullname(row.user)) or row.email or row.user


def mask_mobile(mobile: str | None) -> str | None:
	"""+919876543210 -> +91******3210."""
	if not mobile:
		return None
	head = mobile[:3] if mobile.startswith("+") else ""
	return head + "*" * max(len(mobile) - len(head) - 4, 2) + mobile[-4:]


def _check_sendable(doc) -> list:
	"""Every rule for sending; returns the signer rows."""
	if doc.status not in EDITABLE_STATUSES:
		frappe.throw(_("A {0} contract can't be sent.").format(doc.status.lower()))
	for task in status.unapproved_blocking(doc.name):
		state = _("is still open") if task.status == "Open" else _("was rejected")
		frappe.throw(_("Approval by {0} {1}").format(frappe.utils.get_fullname(task.assignee), state))
	if doc.status not in SENDABLE_STATUSES:
		frappe.throw(_("A {0} contract can't be sent.").format(doc.status.lower()))
	signers = [p for p in doc.participants if cint(p.is_signer)]
	if not signers:
		frappe.throw(_("Add someone to sign before sending."))
	for role in doc.roles:
		if cint(role.is_signer) and not any(p.role_key == role.role_key for p in signers):
			frappe.throw(_("Add someone to sign as {0}.").format(role.label))
	for p in signers:
		if not p.user and not p.email:
			frappe.throw(_("{0} needs an email to sign.").format(who(p)))
		if p.signature_method == "SMS" and not E164.match(p.mobile or ""):
			frappe.throw(_("{0} signs by SMS, so their mobile must be in international format, like +919876543210.").format(who(p)))
	# Required fields a signer fills on their turn may wait; the rest are staff-owned and must be filled now.
	empty = unfilled_required(doc, {p.role_key for p in signers}, written=False)
	if empty:
		frappe.throw(_("Fill {0} before sending.").format(", ".join(empty)))
	check_signing_order(doc, signers)
	return signers


def full_text(doc, signed: bool = False) -> str:
	"""The whole text with every current value filled and nothing hidden: what is sent, signed and printed
	(`signed` adds who signed, when and how to the signature block, for the PDF)."""
	return render(printed_body(doc), **build_render_inputs(doc, values={f.field_key: f.value for f in doc.fields}, signed=signed))


def content_hash(doc) -> str:
	"""SHA-256 of full_text (or of the uploaded PDF, for Sign a PDF): at send it fixes the sent text, at each
	signature the text that signer saw."""
	if doc.source_pdf:
		return hashlib.sha256(attachments.read_contract_file(doc.name, doc.source_pdf)[1]).hexdigest()
	return hashlib.sha256(full_text(doc).encode()).hexdigest()


def issue_link(doc, row, actor: Actor, message: str | None = None, template: str = "sign_request") -> list[dict]:
	"""A fresh token for one signer (hash stored, link not delivered yet) and the items that carry it."""
	raw, row.token_hash = new_token()
	row.token_expires_on = get_datetime(f"{doc.expires_on} 23:59:59")
	row.link_sent_on = None  # set by ack_delivered once pw-server has emailed it
	row.last_reminded_on = now_datetime()  # an undelivered link is sent again only a day later (jobs)
	return notify.sign_request(doc, row, raw, actor.user, message, template)


def replace_link(doc, row, actor: Actor, message: str | None = None, template: str = "sign_request") -> list[dict]:
	"""A new link in place of the row's current one, which then answers "replaced" (resend, daily reminders)."""
	row.replaced_token_hash = row.token_hash or row.replaced_token_hash
	return issue_link(doc, row, actor, message, template)


def mark_delivered(participant: str) -> None:
	"""pw-server emailed this signer's link (ack_delivered): the reminder clock starts now."""
	if not frappe.db.exists(PARTICIPANT, {"name": participant, "parenttype": CONTRACT, "is_signer": 1}):
		frappe.throw(_("Signer {0} not found.").format(participant), frappe.DoesNotExistError)
	now = now_datetime()
	frappe.db.set_value(PARTICIPANT, participant, {"link_sent_on": now, "last_reminded_on": now}, update_modified=False)


def send_for_signing(name: str, actor: Actor, message: str | None = None) -> dict:
	"""Edit or Full; Draft or Ready with every blocking approval approved. Saves a "Before send" version, fixes the
	content hash and dates, locks the text (status Sent) and sends a link to each signer whose turn it is."""
	doc = _load(name, actor)
	signers = _check_sendable(doc)
	# Links from an earlier round (sent, then withdrawn) must not work on this one: they now answer "replaced".
	for row in signers:
		if row.token_hash:
			row.replaced_token_hash, row.token_hash = row.token_hash, None
		row.update(dict.fromkeys(LINK_FIELDS))
	doc.body_html = printed_body(doc)  # from here on the stored text is the sent text
	versions.maybe_snapshot(doc, actor.user, "Before send")
	valid_for = cint(frappe.db.get_value(TEMPLATE, doc.template, "valid_for_days")) if doc.template else 0
	doc.update({"status": "Sent", "content_hash": content_hash(doc), "sent_on": now_datetime(),
		"expires_on": add_days(today(), valid_for or DEFAULT_VALID_FOR_DAYS)})
	turn = current_turn(doc)
	message = doc.sign_message = (message or "").strip() or default_message(doc)
	items = [item for row in turn for item in issue_link(doc, row, actor, message)]
	_save(doc, actor)
	activity.log(name, "Sent", actor, {"to": [who(row) for row in turn]})
	return {"status": doc.status, "notify": items}


def withdraw(name: str, actor: Actor, reason: str) -> dict:
	"""Sent back to Draft with every signature cleared, so the text can change. Old links then answer "withdrawn"."""
	reason = (reason or "").strip()
	if not reason:
		frappe.throw(_("Give a reason for withdrawing."))
	doc = _load(name, actor)
	if doc.status != "Sent":
		frappe.throw(_("Only a sent contract can be withdrawn."))
	# A token issued this round (or a delivered link) means the signer was sent a link that now stops working.
	told = [row for row in doc.participants if cint(row.is_signer) and (row.token_hash or row.link_sent_on)]
	for row in doc.participants:
		row.update(dict.fromkeys(SIGNING_FIELDS + LINK_FIELDS))
		row.status = "Pending"
	doc.update({"status": "Draft", "content_hash": None, "sent_on": None, "expires_on": None})
	_save(doc, actor)
	activity.log(name, "Withdrawn", actor, {"reason": reason})
	return {"status": doc.status, "notify": notify.withdrawn(doc, told, actor.user, reason)}


def resend(name: str, actor: Actor, participant: str) -> dict:
	"""A new link for a signer whose turn it is; the old one is kept as replaced_token_hash, so it answers "replaced"."""
	doc = _load(name, actor)
	if doc.status != "Sent":
		frappe.throw(_("Links can only be resent while the contract is out for signing."))
	row = next((p for p in current_turn(doc) if p.name == participant), None)
	if row is None:
		frappe.throw(_("Only a signer whose turn it is can get a new link."))
	items = replace_link(doc, row, actor, default_message(doc))
	_save(doc, actor)
	activity.log(name, "Resent", actor, {"to": who(row)})
	return {"notify": items}
