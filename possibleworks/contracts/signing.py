# Copyright (c) 2026, Possibleworks and contributors
# For license information, please see license.txt

"""Signing links and what a signer does with one: see the contract, fill their fields, get a code, sign, decline.
Staff sign from the app through sign_as_user, which shares the same core. Raw tokens and codes are never stored,
logged or returned to a browser: rows keep their SHA-256 and codes leave only inside an SMS notify item."""

import base64
import binascii
from datetime import timedelta

import frappe
from frappe import _
from frappe.utils import add_days, cint, get_datetime, get_fullname, now_datetime, validate_email_address

from possibleworks.contracts import activity, attachments, notify, pdf
from possibleworks.contracts.access import CONTRACT, EDITABLE_STATUSES, PARTICIPANT, field_access, field_access_for, is_frozen
from possibleworks.contracts.render_inputs import render_visible
from possibleworks.contracts.sending import content_hash, default_message, issue_link
from possibleworks.contracts.settings import get_settings
from possibleworks.contracts.turns import current_turn
from possibleworks.contracts.types import Actor, LinkError
from possibleworks.contracts.values import set_field_values
from possibleworks.utils.tokens import hash_token, matches, new_code

READ_ONLY_DAYS = 30  # a signer's link stays readable this long after they sign
CODE_VALID = timedelta(minutes=10)  # a code's life, and the window MAX_CODE_SENDS counts in
MAX_CODE_SENDS = 3
MAX_CODE_ATTEMPTS = 5
MAX_SIGNATURE_BYTES = 500 * 1024
PNG_DATA_URL = "data:image/png;base64,"
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
DETAIL_KEYS = ("full_name", "email")  # on the signer's own row
PARTY_DETAIL_KEYS = ("legal_name", "address", "registration_no")  # on their party


# Links

def _closed(doc, row) -> str | None:
	"""Why this row's link no longer works, or None. A signed row stays readable until its token_expires_on."""
	if doc.status in EDITABLE_STATUSES:
		return "withdrawn"
	if doc.status in ("Declined", "Expired"):
		return doc.status.lower()
	expired = bool(row.token_expires_on) and get_datetime(row.token_expires_on) < now_datetime()
	if doc.status == "Completed" and (expired or row.status != "Signed"):
		return "completed"
	return "expired" if expired else None


def resolve_link(token: str, for_update: bool = False) -> tuple:
	"""(contract, participant row) for a raw signing token, or LinkError with the reason it can't be used."""
	hashed = hash_token(token) if isinstance(token, str) and token else None
	found = hashed and frappe.db.get_value(PARTICIPANT, {"token_hash": hashed, "parenttype": CONTRACT}, ["name", "parent"])
	if not found:
		replaced = hashed and frappe.db.exists(PARTICIPANT, {"replaced_token_hash": hashed, "parenttype": CONTRACT})
		raise LinkError("replaced" if replaced else "invalid")
	doc = frappe.get_doc(CONTRACT, found[1], for_update=for_update)
	row = next(p for p in doc.participants if p.name == found[0])
	if reason := _closed(doc, row):
		raise LinkError(reason)
	return doc, row


def _require_unsigned(row) -> None:
	if row.status == "Signed":
		frappe.throw(_("You have already signed this contract."))


def _save(doc, actor: Actor) -> None:
	doc.flags.contract_actor = actor
	doc.save(ignore_permissions=True)  # a server flow: the link (or the staff signer row) was checked by the caller


def _display_name(row) -> str | None:
	return row.full_name or (row.user and get_fullname(row.user)) or row.email


def mask_mobile(mobile: str | None) -> str | None:
	"""+919876543210 -> +91******3210."""
	if not mobile:
		return None
	head = mobile[:3] if mobile.startswith("+") else ""
	return head + "*" * max(len(mobile) - len(head) - 4, 2) + mobile[-4:]


def _details_block(doc, row) -> str | None:
	"""Why this signer may not change their details, or None."""
	if get_settings().block_signee_edits:
		return _("Your details can't be changed on this contract.")
	if row.user:
		return _("Your details come from your PossibleWorks account.")
	if row.status == "Signed" or is_frozen(doc):
		return _("Details can't change once someone has signed.")
	return None


# Signer actions (outsiders, by token)

def get_signing_context(token: str, ip: str | None = None, user_agent: str | None = None) -> dict:
	"""What the signing page shows: the text and fields as this signer may see them (hidden ones left out everywhere).
	Never throws for a bad link: {ok: False, reason}. The first open marks the row Viewed; Viewed is logged once a day."""
	try:
		doc, row = resolve_link(token)
	except LinkError as e:
		return {"ok": False, "reason": e.reason}
	actor = Actor(participant=row.name, ip=ip, user_agent=user_agent)
	if row.status == "Pending":
		row.status = "Viewed"
		# Only a still-Pending row: a signature committed meanwhile (no lock here) must not be overwritten.
		frappe.db.set_value(PARTICIPANT, {"name": row.name, "status": "Pending"}, "status", "Viewed", update_modified=False)
	activity.log(doc.name, "Viewed", actor)
	frappe.local.flags.commit = True  # Frappe commits a GET only when asked
	access = field_access(doc, actor)
	values, html = render_visible(doc, access)
	read_only = row.status == "Signed"
	fields = [{"key": f.field_key, "label": f.label, "fieldtype": f.fieldtype, "options": f.options,
		"required": cint(f.required), "access": access[f.field_key], "value": values[f.field_key]}
		for f in doc.fields if f.field_key in values]
	my = {"full_name": _display_name(row), "email": row.email or (row.user and frappe.db.get_value("User", row.user, "email")),
		"mobile_masked": mask_mobile(row.mobile), "signature_method": row.signature_method or "Click",
		"can_edit_details": not read_only and not _details_block(doc, row)}
	return {"ok": True, "read_only": read_only, "contract": {"title": doc.title, "html": html, "fields": fields, "my": my}}


def save_signer_fields(token: str, values: dict, ip: str | None = None, user_agent: str | None = None) -> dict:
	"""The signer's own Write fields, on their turn and before anyone signed (values.py enforces per field)."""
	doc, row = resolve_link(token)
	_require_unsigned(row)
	set_field_values(doc.name, Actor(participant=row.name, ip=ip, user_agent=user_agent), values)
	return {"ok": True}


def update_my_details(token: str, details: dict) -> dict:
	"""An outsider's name and email, and their party's details (when no staff signs for that party).
	Refused when the tenant blocks it, and once anyone has signed (the parties are part of the signed text)."""
	doc, row = resolve_link(token, for_update=True)
	if reason := _details_block(doc, row):
		frappe.throw(reason, frappe.PermissionError)
	if not isinstance(details, dict) or not details:
		frappe.throw(_("details must be an object."))
	unknown = set(details) - set(DETAIL_KEYS) - set(PARTY_DETAIL_KEYS)
	if unknown:
		frappe.throw(_("You cannot change {0}.").format(", ".join(sorted(unknown))), frappe.PermissionError)
	clean = {k: str(v or "").strip() for k, v in details.items()}
	if "full_name" in clean and not clean["full_name"]:
		frappe.throw(_("Enter your name."))
	if "email" in clean:
		validate_email_address(clean["email"], throw=True)
	row.update({k: clean[k] for k in DETAIL_KEYS if k in clean})
	if party_values := {k: clean[k] for k in PARTY_DETAIL_KEYS if k in clean}:
		party = next((p for p in doc.parties if p.party_key and p.party_key == row.party_key), None)
		if not party or any(p.user and p.party_key == party.party_key for p in doc.participants):
			frappe.throw(_("You cannot change this party's details."), frappe.PermissionError)
		party.update(party_values)
	actor = Actor(participant=row.name)
	_save(doc, actor)
	activity.log(doc.name, "Edited", actor, {"details": sorted(clean)})
	return {"ok": True}


def _send_code(row) -> dict:
	"""A new 6-digit code by SMS, at most MAX_CODE_SENDS per CODE_VALID window. The row keeps only its hash.
	Call with the contract locked, so two requests can't both pass the count."""
	_require_unsigned(row)
	if row.signature_method != "SMS" or not row.mobile:
		frappe.throw(_("This contract isn't signed with an SMS code."))
	now = now_datetime()
	in_window = bool(row.otp_window_start) and now - get_datetime(row.otp_window_start) < CODE_VALID
	if in_window and cint(row.otp_send_count) >= MAX_CODE_SENDS:
		frappe.throw(_("Too many codes requested. Try again in a few minutes."))
	code, hashed = new_code()
	frappe.db.set_value(PARTICIPANT, row.name, {"otp_hash": hashed, "otp_expires_on": now + CODE_VALID, "otp_attempts": 0,
		"otp_window_start": row.otp_window_start if in_window else now,
		"otp_send_count": cint(row.otp_send_count) + 1 if in_window else 1}, update_modified=False)
	# Template sign_code: pw-server sends the DLT text with data.code (Task 21).
	return {"ok": True, "notify": [notify.sms(row.mobile, "sign_code", code=code)]}


def request_sms_code(token: str) -> dict:
	_doc, row = resolve_link(token, for_update=True)
	return _send_code(row)


def sign(token: str, method: str, ip: str | None = None, user_agent: str | None = None, otp: str | None = None,
		signature_image: str | None = None) -> dict:
	doc, row = resolve_link(token)
	return _sign_participant(doc, row, method, Actor(participant=row.name, ip=ip, user_agent=user_agent), otp, signature_image)


def decline(token: str, reason: str, ip: str | None = None) -> dict:
	"""The contract becomes Declined (every other link then answers "declined") and its owner is told."""
	reason = (reason or "").strip()
	if not reason:
		frappe.throw(_("Give a reason for declining."))
	doc, row = resolve_link(token, for_update=True)
	_require_unsigned(row)
	actor = Actor(participant=row.name, ip=ip)
	row.status, doc.status = "Declined", "Declined"
	_save(doc, actor)
	activity.log(doc.name, "Declined", actor, {"reason": reason})
	return {"ok": True, "status": doc.status, "notify": notify.to_staff(doc.owner, "contract_declined", doc, None,
		participant_name=_display_name(row), reason=reason)}


def get_signed_file(token: str) -> dict:
	"""The signed copy's file url (pw-server fetches it with the admin key), while the link is readable."""
	doc, row = resolve_link(token)
	if not doc.signed_pdf:
		frappe.throw(_("The signed copy isn't ready yet."))
	activity.log(doc.name, "Downloaded", Actor(participant=row.name))
	frappe.local.flags.commit = True  # Frappe commits a GET only when asked
	return {"file_url": doc.signed_pdf}


def get_signing_file(token: str, file_url: str) -> tuple[str, bytes]:
	"""(file name, bytes) of a file attached to this signer's contract (images in the text), or the company logo."""
	doc, _row = resolve_link(token)
	return attachments.read_contract_file(doc.name, file_url)


# Staff signers (from the app, as the logged-in user)

def _staff_row(name: str, user: str, for_update: bool = False) -> tuple:
	"""The contract and the user's own signer row (the one whose turn it is, if they hold several)."""
	doc = frappe.get_doc(CONTRACT, name, for_update=for_update)
	rows = [p for p in doc.participants if cint(p.is_signer) and p.user == user]
	if not rows:
		frappe.throw(_("You are not signing this contract."), frappe.PermissionError)
	turn = {p.name for p in current_turn(doc)}
	return doc, next((p for p in rows if p.name in turn), rows[0])


def sign_as_user(name: str, user: str, method: str, otp: str | None = None, signature_image: str | None = None) -> dict:
	doc, row = _staff_row(name, user)
	return _sign_participant(doc, row, method, Actor(user=user), otp, signature_image)


def request_code_as_user(name: str, user: str) -> dict:
	doc, row = _staff_row(name, user, for_update=True)
	if reason := _closed(doc, row):
		raise LinkError(reason)
	return _send_code(row)


# The shared core

def _check_code(row, otp) -> str | None:
	"""None when the code is right; otherwise why not. A wrong code counts towards the lock and is saved at once,
	so the caller must return (not throw, which would roll the count back)."""
	if not row.otp_hash or not row.otp_expires_on or get_datetime(row.otp_expires_on) < now_datetime():
		return _("The code has expired. Request a new one.")
	if cint(row.otp_attempts) >= MAX_CODE_ATTEMPTS:
		return _("Too many wrong codes. Request a new one.")
	if not matches(str(otp or ""), row.otp_hash):
		frappe.db.set_value(PARTICIPANT, row.name, "otp_attempts", cint(row.otp_attempts) + 1, update_modified=False)
		return _("Wrong code.")
	return None


def _save_signature(doc, row, image) -> str:
	"""A drawn signature (PNG data URL, at most MAX_SIGNATURE_BYTES) as a private File on the contract; returns its url."""
	data = image if isinstance(image, str) else ""
	if not data.startswith(PNG_DATA_URL):
		frappe.throw(_("Draw your signature."))
	if len(data) - len(PNG_DATA_URL) > MAX_SIGNATURE_BYTES * 4 // 3 + 4:  # refuse before decoding
		frappe.throw(_("The signature image can be at most 500 KB."))
	try:
		content = base64.b64decode(data[len(PNG_DATA_URL):], validate=True)
	except (binascii.Error, ValueError):
		frappe.throw(_("The signature must be a PNG image."))
	if not content.startswith(PNG_MAGIC):
		frappe.throw(_("The signature must be a PNG image."))
	if len(content) > MAX_SIGNATURE_BYTES:
		frappe.throw(_("The signature image can be at most 500 KB."))
	f = frappe.get_doc({"doctype": "File", "file_name": f"signature-{row.name}.png", "attached_to_doctype": CONTRACT,
		"attached_to_name": doc.name, "is_private": 1, "content": content})
	f.insert(ignore_permissions=True)
	return f.file_url


def _finalize(doc, actor: Actor) -> None:
	"""The signed copy. If it fails the signatures still stand: log it and retry in the background."""
	frappe.db.savepoint("signed_pdf")
	try:
		pdf.finalize(doc)
	except Exception:
		frappe.db.rollback(save_point="signed_pdf")
		frappe.log_error(f"Signed PDF failed for {doc.name}")
		activity.log(doc.name, "PDF failed", actor)
		frappe.enqueue("possibleworks.contracts.pdf.retry", name=doc.name, enqueue_after_commit=True)


def _sign_participant(doc, row, method: str, actor: Actor, otp: str | None = None, image: str | None = None) -> dict:
	"""Sign for one signer row. Locks the contract first and judges everything on the locked copy, so two last
	signers signing at once complete it (and make its PDF) exactly once."""
	doc = frappe.get_doc(CONTRACT, doc.name, for_update=True)
	row = next(p for p in doc.participants if p.name == row.name)
	if reason := _closed(doc, row):
		raise LinkError(reason)
	_require_unsigned(row)
	if row.name not in {p.name for p in current_turn(doc)}:
		frappe.throw(_("It is not your turn to sign yet"))
	writes = field_access_for(doc, row.role_key)
	empty = [f.label for f in doc.fields if cint(f.required) and f.value in (None, "") and writes.get(f.field_key) == "write"]
	if empty:
		frappe.throw(_("Fill {0} before signing.").format(", ".join(empty)))
	expected = row.signature_method or "Click"
	if method != expected:
		frappe.throw(_("This contract is signed with the {0} method.").format(expected))
	if method == "SMS" and (error := _check_code(row, otp)):
		return {"ok": False, "error": error}
	now = now_datetime()
	row.update({"status": "Signed", "signed_on": now, "signed_ip": actor.ip, "user_agent": actor.user_agent,
		"signed_content_hash": content_hash(doc), "token_expires_on": add_days(now, READ_ONLY_DAYS),
		"signature_file": _save_signature(doc, row, image) if method == "Draw" else None,
		"otp_hash": None, "otp_expires_on": None, "otp_attempts": 0})
	items = []
	if all(p.status == "Signed" for p in doc.participants if cint(p.is_signer)):
		doc.status, doc.completed_on = "Completed", now
	else:  # the next turn's signers, who have no link yet (ordered signing)
		sender, message = Actor(user=doc.owner), default_message(doc)
		items = [i for p in current_turn(doc) if not p.token_hash for i in issue_link(doc, p, sender, message)]
	_save(doc, actor)
	activity.log(doc.name, "Signed", actor, {"method": method})
	if doc.status == "Completed":
		activity.log(doc.name, "Completed", actor)
		items += notify.to_staff(doc.owner, "contract_completed", doc, None)
		_finalize(doc, actor)
	return {"ok": True, "status": doc.status, "notify": items}
