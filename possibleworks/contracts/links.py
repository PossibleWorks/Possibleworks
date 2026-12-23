# Copyright (c) 2026, Possibleworks and contributors
# For license information, please see license.txt

"""Linked contracts and amendments. Links are not content: they never touch status, versions or approvals."""

import frappe
from frappe import _
from frappe.utils import escape_html, formatdate

from possibleworks.contracts import activity, creation
from possibleworks.contracts.access import CONTRACT, can_link, require_contract_permission
from possibleworks.contracts.types import Actor

LINK = "Possibleworks Contract Link"
OPPOSITE = {"Amends": "Amended by", "Amended by": "Amends", "Renews": "Renewed by", "Renewed by": "Renews", "Related": "Related"}
# What a caller may ask for; the other side is written for them.
SUFFIX = " — Amendment"
TITLE_MAX = 140  # Data field length
REQUESTABLE = ("Amends", "Renews", "Related")


def _require_link_access(names, user: str) -> None:
	if not all(can_link(n, user) for n in names):
		frappe.throw(_("You need Link access on both contracts."), frappe.PermissionError)


def _lock(*names) -> dict:
	"""Both contracts locked in name order, so two opposite requests cannot deadlock."""
	return {n: frappe.get_doc(CONTRACT, n, for_update=True) for n in sorted(names)}


def _save(doc, actor: Actor) -> None:
	doc.flags.contract_actor = actor
	doc.save(ignore_permissions=True)  # callers checked access; the save runs the contract's own validation


def _add_pair(name: str, other: str, relation: str, actor: Actor) -> None:
	"""Write both sides in the caller's transaction. Callers checked access."""
	if name == other:
		frappe.throw(_("A contract cannot be linked to itself."))
	docs = _lock(name, other)
	if any(r.linked_contract == other for r in docs[name].links):
		frappe.throw(_("These contracts are already linked."))
	for mine, theirs, rel in ((name, other, relation), (other, name, OPPOSITE[relation])):
		docs[mine].append("links", {"linked_contract": theirs, "relation": rel})
		_save(docs[mine], actor)
		activity.log(mine, "Linked", actor, {"other": theirs, "relation": rel})


def link_contract(name: str, other: str, relation: str, actor: Actor) -> None:
	if relation not in REQUESTABLE:
		frappe.throw(_("Relation must be one of {0}.").format(", ".join(REQUESTABLE)))
	_require_link_access((name, other), actor.user)
	_add_pair(name, other, relation, actor)


def unlink_contract(name: str, other: str, actor: Actor) -> None:
	_require_link_access((name, other), actor.user)
	docs = _lock(name, other)
	if not any(r.linked_contract == other for r in docs[name].links):
		return
	for mine, theirs in ((name, other), (other, name)):
		relation = next(r.relation for r in docs[mine].links if r.linked_contract == theirs)
		docs[mine].links = [r for r in docs[mine].links if r.linked_contract != theirs]
		_save(docs[mine], actor)
		activity.log(mine, "Unlinked", actor, {"other": theirs, "relation": relation})


def drop_links_to(name: str, actor: Actor) -> None:
	"""A draft about to be deleted: the other contracts' rows pointing at it go too (links are not content, so this
	never touches their status or versions). The caller checked it may delete `name`."""
	rows = frappe.get_all(LINK, filters={"parenttype": CONTRACT, "linked_contract": name, "parent": ["!=", name]},
		fields=["parent", "relation"], order_by="parent asc")
	# In name order, like _lock. Two deletes of drafts linking to each other can still deadlock (each already holds its
	# own row); MariaDB then rolls one back and that user retries.
	for row in rows:
		frappe.db.get_value(CONTRACT, row.parent, "name", for_update=True)
	for row in rows:
		frappe.db.delete(LINK, {"parenttype": CONTRACT, "parent": row.parent, "linked_contract": name})
		activity.log(row.parent, "Unlinked", actor, {"other": name, "relation": row.relation})


def create_amendment(name: str, actor: Actor) -> str:
	"""A Draft copy of a Completed contract with a plain-text reference to it. Needs Edit on the original; creating
	in its space needs Manage contracts (checked by the insert)."""
	require_contract_permission(name, "write", actor.user)
	src = frappe.get_doc(CONTRACT, name, for_update=True)
	if src.status != "Completed":
		frappe.throw(_("Only a completed contract can be amended."))
	if src.source_pdf:
		frappe.throw(_("A contract made from an uploaded PDF can't be amended here. Upload the amended PDF with Sign a PDF."))
	note = f"<p>This amends contract {escape_html(src.name)} signed on {escape_html(formatdate(src.completed_on))}.</p>"
	new = creation.create_from_contract(src, f"{src.title[:TITLE_MAX - len(SUFFIX)]}{SUFFIX}", note + (src.body_html or ""))
	_add_pair(new, name, "Amends", actor)
	return new
