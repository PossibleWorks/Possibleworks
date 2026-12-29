# Copyright (c) 2026, Possibleworks and contributors
# For license information, please see license.txt
"""Contracts methods called through the pw-server broker as the logged-in user.
Thin: check the switch and access, delegate, return. Doc permissions come from hooks."""

import functools
from typing import Literal

import frappe

from possibleworks.contracts import access, activity, attachments, contacts, contract_view, creation, drafts, jobs, links, listing, manage, pdf, people, sending, sharing, signing, status, tasks, values as contract_values, versions
from possibleworks.contracts.access import (
	CONTRACT,
	PREVIEWABLE,
	SPACE,
	TEMPLATE,
	can_create_contracts,
	has_contracts_role,
	is_contract_admin,
	require_contract_admin,
	require_contracts_role,
	space_access_many,
)
from possibleworks.contracts.broker import broker_notify, require_broker
from possibleworks.contracts.render import render
from possibleworks.contracts.render_inputs import build_render_inputs, company_logo_url, printed_body
from possibleworks.contracts.settings import get_settings, require_enabled
from possibleworks.contracts.templates import save_template as _save_template, template_dict
from possibleworks.contracts.txn import fresh_reads
from possibleworks.contracts.types import Actor, LinkError

DATA_FIELD = "Contract Data Field"
# Fields a browser may set. space_for is fixed once created (children must match their parent).
SPACE_CREATE_FIELDS = ("space_name", "parent_contract_space", "space_for", "members")
SPACE_UPDATE_FIELDS = ("space_name", "parent_contract_space", "members")
DATA_FIELD_FIELDS = ("field_key", "label", "fieldtype", "options", "description")


def _upsert(doctype: str, data: dict, create_fields, update_fields, **defaults) -> str:
	"""Insert or update one doc with only the allowed fields; Frappe checks permissions."""
	if data.get("name"):
		doc = frappe.get_doc(doctype, data["name"])
		doc.update({k: data[k] for k in update_fields if k in data})
		doc.save()
	else:
		doc = frappe.get_doc({"doctype": doctype, **defaults, **{k: data[k] for k in create_fields if k in data}})
		doc.insert()
	return doc.name


def _parse_doc(doc: dict | str) -> dict:
	data = frappe.parse_json(doc)
	if not isinstance(data, dict):
		frappe.throw(frappe._("doc must be an object."))
	return data


def _members(data: dict) -> dict:
	if "members" in data:
		members = data["members"] or []
		if not isinstance(members, list) or not all(isinstance(m, dict) for m in members):
			frappe.throw(frappe._("members must be a list of objects."))
		data["members"] = [{"user": m.get("user"), "access": m.get("access")} for m in members]
	return data


@frappe.whitelist()
@broker_notify
def get_contracts_config() -> dict:
	user = frappe.session.user
	enabled = get_settings().enabled
	return {
		"enabled": enabled,
		"is_admin": enabled and is_contract_admin(user),
		"can_create": enabled and can_create_contracts(user),
		# Without a role a user only opens contracts shared with them (e.g. an approver), not templates.
		"has_role": enabled and has_contracts_role(user),
		"logo_url": company_logo_url() if enabled else None,  # shown in the editor's logo box
	}


@frappe.whitelist()
@broker_notify
def list_spaces(space_for: str | None = None) -> list[dict]:
	require_enabled()
	rows = frappe.get_list(
		SPACE,
		filters={"space_for": space_for} if space_for else {},
		fields=["name", "space_name", "parent_contract_space", "space_for", "lft", "rgt"],
		order_by="lft asc",
		limit_page_length=0,
	)
	levels = space_access_many(rows, frappe.session.user)
	counts = _space_counts(rows)
	return [
		{"name": r.name, "space_name": r.space_name, "parent": r.parent_contract_space,
			"space_for": r.space_for, "my_access": levels[r.name], "count": counts[r.name]}
		for r in rows
	]


def _space_counts(rows) -> dict[str, int]:
	"""How many contracts (or templates) the user can open in each space, its sub-spaces included."""
	direct: dict[str, int] = {}
	for space_for in {r.space_for for r in rows}:
		grouped = frappe.get_list(CONTRACT if space_for == "Contracts" else TEMPLATE,
			fields=["space", {"COUNT": "*", "as": "total"}], group_by="space", limit_page_length=0)
		direct.update({g.space: g.total for g in grouped})
	return {r.name: sum(direct.get(s.name, 0) for s in rows if r.lft <= s.lft and s.rgt <= r.rgt) for r in rows}


@frappe.whitelist()
@broker_notify
def get_space(name: str) -> dict:
	require_enabled()
	doc = frappe.get_doc(SPACE, name)
	doc.check_permission("read")
	# Members of the spaces above reach this one too; only the ones above that the user can open are named.
	above = frappe.get_list(SPACE, filters={"lft": ["<", doc.lft], "rgt": [">", doc.rgt]},
		fields=["name", "space_name"], order_by="lft asc", limit_page_length=0)
	return {
		"name": doc.name, "space_name": doc.space_name, "parent": doc.parent_contract_space,
		"space_for": doc.space_for, "members": [{"user": m.user, "access": m.access} for m in doc.members],
		"inherited": [{"user": m.user, "access": m.access, "space_name": s.space_name}
			for s in above for m in frappe.get_doc(SPACE, s.name).members],
	}


@frappe.whitelist()
@broker_notify
def save_space(doc: dict | str) -> str:
	require_enabled()
	data = _members(_parse_doc(doc))
	# Every space is a folder that may hold sub-spaces.
	return _upsert(SPACE, data, SPACE_CREATE_FIELDS, SPACE_UPDATE_FIELDS, is_group=1)


@frappe.whitelist()
@broker_notify
def list_data_fields() -> list[dict]:
	require_enabled()
	return frappe.get_list(
		DATA_FIELD,
		fields=["name", "field_key", "label", "fieldtype", "options", "description"],
		order_by="label asc",
		limit_page_length=0,
	)


@frappe.whitelist()
@broker_notify
def save_data_field(doc: dict | str) -> str:
	require_enabled()
	return _upsert(DATA_FIELD, _parse_doc(doc), DATA_FIELD_FIELDS, DATA_FIELD_FIELDS)


@frappe.whitelist()
@broker_notify
def list_contract_people() -> list[dict]:
	require_enabled()
	require_contract_admin()
	return people.list_people()


@frappe.whitelist(methods=["POST"])
@broker_notify
def set_contract_role(user: str, role: str | None = None) -> None:
	require_enabled()
	require_contract_admin()
	people.set_role(user, role, frappe.session.user)


@frappe.whitelist()
@broker_notify
def list_templates(space: str | None = None) -> list[dict]:
	require_enabled()
	return frappe.get_list(
		TEMPLATE,
		filters={"space": space} if space else {},
		fields=["name", "title", "space", "modified"],
		order_by="title asc",
		limit_page_length=0,
	)


@frappe.whitelist()
@broker_notify
def get_template(name: str) -> dict:
	require_enabled()
	doc = frappe.get_doc(TEMPLATE, name)
	doc.check_permission("read")
	return template_dict(doc)


@frappe.whitelist(methods=["POST"])
@broker_notify
def save_template(doc: dict | str) -> str:
	require_enabled()
	return _save_template(_parse_doc(doc))


@frappe.whitelist(methods=["POST"])
@broker_notify
def delete_template(name: str) -> None:
	require_enabled()
	doc = frappe.get_doc(TEMPLATE, name)
	doc.check_permission("delete")  # before the count, so only someone who may delete learns it
	used = frappe.db.count(CONTRACT, {"template": name})
	if used:  # Frappe refuses this too (linked records), in words that mean little to a user
		frappe.throw(
			frappe._("“{0}” can't be deleted because 1 contract was made from it.").format(doc.title)
			if used == 1
			else frappe._("“{0}” can't be deleted because {1} contracts were made from it.").format(doc.title, used)
		)
	frappe.delete_doc(TEMPLATE, name)


@frappe.whitelist()
@broker_notify
def preview(doctype: Literal["Possibleworks Contract Template", "Possibleworks Contract"], name: str, as_role: str | None = None) -> dict:
	require_enabled()
	if doctype not in PREVIEWABLE:
		frappe.throw(frappe._("Cannot preview {0}.").format(doctype))
	doc = frappe.get_doc(doctype, name)
	doc.check_permission("read")
	if as_role and as_role not in {r.role_key for r in doc.roles}:
		frappe.throw(frappe._("Unknown role {0}.").format(as_role))
	return {"html": render(printed_body(doc), **build_render_inputs(doc, as_role=as_role))}


@frappe.whitelist(methods=["POST"])
@broker_notify
def create_contract_from_template(template: str, space: str, title: str, participants: list | str | None = None) -> str:
	require_enabled()
	return creation.create_from_template(template, space, title, frappe.parse_json(participants) or [])


@frappe.whitelist(methods=["POST"])
@broker_notify
def create_blank_contract(space: str, title: str) -> str:
	require_enabled()
	return creation.create_blank(space, title)


@frappe.whitelist(methods=["POST"])
@broker_notify
def create_from_pdf(space: str, title: str, file_url: str) -> str:
	require_enabled()
	return creation.create_from_pdf(space, title, file_url, frappe.session.user)


@frappe.whitelist(methods=["POST"])
@fresh_reads
@broker_notify
def set_field_values(name: str, values: dict | str) -> None:
	require_enabled()
	frappe.get_doc(CONTRACT, name).check_permission("read")
	contract_values.set_field_values(name, Actor(user=frappe.session.user), frappe.parse_json(values))


@frappe.whitelist()
@broker_notify
def list_versions(name: str) -> list[dict]:
	require_enabled()
	return versions.list_versions(name, frappe.session.user)


@frappe.whitelist(methods=["POST"])
@fresh_reads
@broker_notify
def restore_version(version: str) -> None:
	require_enabled()
	versions.restore_version(version, Actor(user=frappe.session.user))


@frappe.whitelist()
@broker_notify
def list_activity(name: str) -> list[dict]:
	require_enabled()
	return activity.list_activity(name, frappe.session.user)


@frappe.whitelist(methods=["POST"])
@fresh_reads
@broker_notify
def share(name: str, people: list | str) -> dict:
	require_enabled()
	return sharing.share(name, frappe.parse_json(people), Actor(user=frappe.session.user))


@frappe.whitelist(methods=["POST"])
@fresh_reads
@broker_notify
def unshare(name: str, person: dict | str) -> dict:
	require_enabled()
	return sharing.unshare(name, frappe.parse_json(person), Actor(user=frappe.session.user))


@frappe.whitelist(methods=["POST"])
@fresh_reads
@broker_notify
def add_task(name: str, task_type: str, assignee: str, due_on: str | None = None, blocks_signing: int = 0,
		remind_days_before: int | None = None) -> dict:
	require_enabled()
	return tasks.add_task(name, task_type, assignee, due_on, blocks_signing, remind_days_before, actor=Actor(user=frappe.session.user))


@frappe.whitelist(methods=["POST"])
@fresh_reads
@broker_notify
def decide_task(task: str, decision: Literal["Approve", "Reject", "Done"], comment: str | None = None) -> dict:
	require_enabled()
	return tasks.decide_task(task, decision, comment, actor=Actor(user=frappe.session.user))


@frappe.whitelist(methods=["POST"])
@fresh_reads
@broker_notify
def submit_for_approval(name: str) -> dict:
	require_enabled()
	return status.submit_for_approval(name, Actor(user=frappe.session.user))


@frappe.whitelist(methods=["POST"])
@fresh_reads
@broker_notify
def send_for_signing(name: str, message: str | None = None) -> dict:
	require_enabled()
	return sending.send_for_signing(name, Actor(user=frappe.session.user), message)


@frappe.whitelist(methods=["POST"])
@fresh_reads
@broker_notify
def withdraw(name: str, reason: str) -> dict:
	require_enabled()
	return sending.withdraw(name, Actor(user=frappe.session.user), reason)


@frappe.whitelist(methods=["POST"])
@fresh_reads
@broker_notify
def resend(name: str, participant: str) -> dict:
	require_enabled()
	return sending.resend(name, Actor(user=frappe.session.user), participant)


@frappe.whitelist(methods=["POST"])
@fresh_reads
@broker_notify
def sign_as_user(name: str, method: str, otp: str | None = None, signature_image: str | None = None,
		ip: str | None = None, user_agent: str | None = None) -> dict:
	"""ip and user_agent are the staff signer's own, set by pw-server (never from the browser body)."""
	require_enabled()
	_drop_secrets()
	return signing.sign_as_user(name, frappe.session.user, method, otp, signature_image, ip, user_agent)


@frappe.whitelist(methods=["POST"])
@fresh_reads
@broker_notify
def request_sign_code(name: str) -> dict:
	"""An SMS code for a staff signer whose method is SMS (the code goes out only in the notify item)."""
	require_enabled()
	return signing.request_code_as_user(name, frappe.session.user)


@frappe.whitelist()
@broker_notify
def list_tasks(name: str) -> list[dict]:
	require_enabled()
	return tasks.list_tasks(name, frappe.session.user)


@frappe.whitelist(methods=["POST"])
@fresh_reads
@broker_notify
def link_contract(name: str, other: str, relation: Literal["Amends", "Renews", "Related"]) -> None:
	require_enabled()
	links.link_contract(name, other, relation, Actor(user=frappe.session.user))


@frappe.whitelist(methods=["POST"])
@fresh_reads
@broker_notify
def unlink_contract(name: str, other: str) -> None:
	require_enabled()
	links.unlink_contract(name, other, Actor(user=frappe.session.user))


@frappe.whitelist(methods=["POST"])
@fresh_reads
@broker_notify
def create_amendment(name: str) -> str:
	require_enabled()
	return links.create_amendment(name, Actor(user=frappe.session.user))



@frappe.whitelist()
@broker_notify
def list_contracts(space: str | None = None, filters: list | str | None = None, search: str | None = None,
		columns: list | str | None = None, page: int = 0, page_size: int = 50) -> dict:
	require_enabled()
	return listing.list_contracts(frappe.session.user, space, frappe.parse_json(filters) or [], search,
		frappe.parse_json(columns) or [], page, page_size)


@frappe.whitelist()
@broker_notify
def home_summary() -> dict:
	require_enabled()
	return listing.home_summary(frappe.session.user)


@frappe.whitelist(methods=["POST"])
@fresh_reads
@broker_notify
def rename_contract(name: str, title: str) -> None:
	require_enabled()
	manage.rename(name, title, Actor(user=frappe.session.user))


@frappe.whitelist(methods=["POST"])
@fresh_reads
@broker_notify
def duplicate_contract(name: str) -> str:
	require_enabled()
	return manage.duplicate(name, Actor(user=frappe.session.user))


@frappe.whitelist(methods=["POST"])
@fresh_reads
@broker_notify
def move_contract(name: str, space: str) -> None:
	require_enabled()
	manage.move(name, space, Actor(user=frappe.session.user))


@frappe.whitelist(methods=["POST"])
@fresh_reads
@broker_notify
def delete_contract(name: str) -> None:
	require_enabled()
	manage.delete(name, Actor(user=frappe.session.user))


@frappe.whitelist()
@broker_notify
def get_contract(name: str) -> dict:
	require_enabled()
	return contract_view.get_contract(name, frappe.session.user)


@frappe.whitelist(methods=["POST"])
@fresh_reads
@broker_notify
def save_draft(name: str, body_html: str, modified: str, title: str | None = None, parties: list | str | None = None,
		participants: list | str | None = None, private_note: str | None = None) -> dict:
	require_enabled()
	return drafts.save_draft(name, Actor(user=frappe.session.user), body_html, modified, title,
		frappe.parse_json(parties), frappe.parse_json(participants), private_note)


@frappe.whitelist(methods=["POST"])
@broker_notify
def attach_file() -> dict:
	"""Called by upload_file (method=…) with form field `contract`; upload_file has read the file into frappe.local."""
	require_enabled()
	if not frappe.form_dict.get("contract"):
		frappe.throw(frappe._("contract is required."))
	return attachments.attach(frappe.form_dict.contract, getattr(frappe.local, "uploaded_filename", None),
		getattr(frappe.local, "uploaded_file", None), frappe.session.user)


@frappe.whitelist()
@broker_notify
def list_attachments(name: str) -> list[dict]:
	require_enabled()
	return attachments.list_attachments(name, frappe.session.user)


@frappe.whitelist()
@broker_notify
def get_file(file_url: str) -> None:
	"""The file's bytes as a download reply, after attachments.read_file checked the caller can read its contract."""
	require_enabled()
	filename, content = attachments.read_file(file_url, frappe.session.user)
	frappe.response.update({"type": "binary", "filename": filename, "filecontent": content})


@frappe.whitelist()
@broker_notify
def download_pdf(name: str) -> None:
	"""The signed copy (Completed) or a Draft preview, as a download reply."""
	require_enabled()
	filename, content = pdf.download(name, frappe.session.user)
	frappe.response.update({"type": "binary", "filename": filename, "filecontent": content})


@frappe.whitelist()
@broker_notify
def get_render(name: str) -> str:
	"""The contract as self-contained HTML for the caller (their field access), which pw-server turns into a Word file."""
	require_enabled()
	return pdf.export_html(name, frappe.session.user)


@frappe.whitelist()
@broker_notify
def list_staff() -> list[dict]:
	"""Enabled staff, for picking people on a contract; any Contracts user may list them (saves check each person again)."""
	require_enabled()
	require_contracts_role()
	return [{"user": p["user"], "full_name": p["full_name"], "has_role": bool(p["contract_role"])} for p in people.list_people()]


@frappe.whitelist()
@broker_notify
def space_access_report() -> list[dict]:
	require_enabled()
	return access.space_access_report()


@frappe.whitelist()
@broker_notify
def search_contacts(q: str | None = None) -> list[dict]:
	require_enabled()
	require_contracts_role()
	return contacts.search(q)


@frappe.whitelist(methods=["POST"])
@fresh_reads
@broker_notify
def save_contact(doc: dict | str) -> str:
	require_enabled()
	require_contracts_role()
	return contacts.save(_parse_doc(doc))


def _drop_secrets() -> None:
	"""Take the code and the drawn image out of form_dict once read: Frappe copies form_dict into Error Log and
	request logs, and its sanitizer only masks keys like token or password, so a raw code would sit there."""
	for key in ("otp", "signature_image"):
		frappe.form_dict.pop(key, None)


# Outside signers. Plain whitelist, not allow_guest: only pw-server's public signing route calls these, with the
# tenant admin key (the RFQ portal pattern). The raw token is the signer's credential; ip and user_agent are the
# signer's own, passed on by pw-server.


def _link_reply(fn):
	"""A LinkError becomes {ok: False, reason, message} (pw-server reads the reason, not the text); its work is undone.
	Put it under @fresh_reads."""

	@functools.wraps(fn)
	def wrapper(*args, **kwargs):
		try:
			return fn(*args, **kwargs)
		except LinkError as e:
			if not frappe.flags.in_test:  # IntegrationTestCase rolls each test back itself
				frappe.db.rollback()
			return {"ok": False, "reason": e.reason, "message": str(e)}

	return wrapper

# Outside-signer methods (token only). No require_enabled(): spec — a link already sent keeps working until it
# expires even if Contracts is switched off; nothing new can be sent while it's off.
@frappe.whitelist(methods=["POST"])
@fresh_reads
@broker_notify
def get_signing_context(token: str, ip: str | None = None, user_agent: str | None = None) -> dict:
	return signing.get_signing_context(token, ip, user_agent)


@frappe.whitelist(methods=["POST"])
@fresh_reads
@_link_reply
@broker_notify
def save_signer_fields(token: str, values: dict | str, ip: str | None = None, user_agent: str | None = None) -> dict:
	return signing.save_signer_fields(token, frappe.parse_json(values), ip, user_agent)


@frappe.whitelist(methods=["POST"])
@fresh_reads
@_link_reply
@broker_notify
def update_my_details(token: str, details: dict | str, ip: str | None = None, user_agent: str | None = None) -> dict:
	return signing.update_my_details(token, frappe.parse_json(details), ip, user_agent)


@frappe.whitelist(methods=["POST"])
@fresh_reads
@_link_reply
@broker_notify
def request_sms_code(token: str) -> dict:
	return signing.request_sms_code(token)


@frappe.whitelist(methods=["POST"])
@fresh_reads
@_link_reply
@broker_notify
def sign(token: str, method: str, ip: str | None = None, user_agent: str | None = None, otp: str | None = None,
		signature_image: str | None = None) -> dict:
	_drop_secrets()
	return signing.sign(token, method, ip, user_agent, otp, signature_image)


@frappe.whitelist(methods=["POST"])
@fresh_reads
@_link_reply
@broker_notify
def decline(token: str, reason: str, ip: str | None = None) -> dict:
	return signing.decline(token, reason, ip)


@frappe.whitelist(methods=["POST"])
@fresh_reads
@_link_reply
@broker_notify
def get_signed_file(token: str) -> dict:
	return signing.get_signed_file(token)


@frappe.whitelist(methods=["POST"])
@broker_notify
def get_signing_file(token: str, file_url: str) -> None:
	"""A file attached to the signer's contract (an image in the text) as a download reply."""
	filename, content = signing.get_signing_file(token, file_url)
	frappe.response.update({"type": "binary", "filename": filename, "filecontent": content})


# Broker only: pw-server calls these with the broker secret (contracts/broker.py).


@frappe.whitelist(methods=["POST"])
@fresh_reads
@broker_notify
def collect_due_notifications() -> dict:
	"""The daily tick: expiries, reminders, renewal alerts and late signed copies, as notify items."""
	require_broker()
	if not get_settings().enabled:
		return {"notify": []}
	return jobs.collect_due_notifications()


@frappe.whitelist(methods=["POST"])
@broker_notify
def ack_delivered(participant: str) -> None:
	"""pw-server emailed this signer's link (args as contractNotifier sends them)."""
	require_broker()
	sending.mark_delivered(participant)
