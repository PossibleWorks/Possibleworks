# Copyright (c) 2026, Possibleworks and contributors
# For license information, please see license.txt

"""The contract list's row actions: rename, duplicate, move, delete. Each is a normal permissioned write, so the
contract's permission hooks (access.contract_has_permission) and validate decide who may do it."""

import frappe
from frappe import _

from possibleworks.contracts import activity, creation, links
from possibleworks.contracts.access import CONTRACT, EDITABLE_STATUSES, require_contract_permission
from possibleworks.contracts.types import Actor

COPY_SUFFIX = " (copy)"


def _save(doc, actor: Actor) -> None:
	doc.flags.contract_actor = actor
	doc.save()  # checks write: Edit, and Manage contracts on both spaces for a move


def rename(name: str, title: str, actor: Actor) -> None:
	"""Edit, while the text may still change (a sent contract keeps the title its signers saw)."""
	title = (title or "").strip()
	if not title or len(title) > links.TITLE_MAX:
		frappe.throw(_("A title needs 1 to {0} characters.").format(links.TITLE_MAX))
	require_contract_permission(name, "write", actor.user)
	doc = frappe.get_doc(CONTRACT, name, for_update=True)
	if doc.status not in EDITABLE_STATUSES:
		frappe.throw(_("A {0} contract can no longer be renamed.").format(doc.status.lower()))
	old, doc.title = doc.title, title
	_save(doc, actor)
	activity.log(name, "Renamed", actor, {"from": old, "to": title})


def duplicate(name: str, actor: Actor) -> str:
	"""A new Draft in the same space with the same text, parties, people and values; never signatures or links."""
	require_contract_permission(name, "read", actor.user)
	src = frappe.get_doc(CONTRACT, name)
	if src.source_pdf:
		frappe.throw(_("A contract made from an uploaded PDF can't be duplicated. Upload the PDF again with Sign a PDF."))
	title = f"{src.title[:links.TITLE_MAX - len(COPY_SUFFIX)]}{COPY_SUFFIX}"
	return creation.create_from_contract(src, title, src.body_html or "")  # the insert checks Manage contracts


def move(name: str, space: str, actor: Actor) -> None:
	"""Any status (the space is where a contract is kept, not what was signed)."""
	require_contract_permission(name, "read", actor.user)
	doc = frappe.get_doc(CONTRACT, name, for_update=True)
	if not space or doc.space == space:
		frappe.throw(_("Pick another space to move the contract to."))
	old, doc.space = doc.space, space
	_save(doc, actor)
	activity.log(name, "Moved", actor, {"from": old, "to": space})


def delete(name: str, actor: Actor) -> None:
	"""Full, and Draft only: a sent or signed contract keeps its audit trail."""
	require_contract_permission(name, "read", actor.user)
	if frappe.db.get_value(CONTRACT, name, "status", for_update=True) != "Draft":
		frappe.throw(_("Only a draft contract can be deleted."))
	require_contract_permission(name, "delete", actor.user)  # Full, checked before the other side's links go
	links.drop_links_to(name, actor)
	frappe.delete_doc(CONTRACT, name)
