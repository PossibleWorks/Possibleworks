# Copyright (c) 2026, Possibleworks and contributors
# For license information, please see license.txt

"""Sharing a contract. grant() is the one place non-signer access rows are added or re-levelled (share, task assignees)."""

import frappe
from frappe import _

from possibleworks.contracts import activity, notify
from possibleworks.contracts.access import CONTRACT, contract_access
from possibleworks.contracts.creation import participant_row
from possibleworks.contracts.types import Actor


def _same_person(row, person: dict) -> bool:
	"""A share row (never a signer row) for the same staff user, or the same outsider email."""
	if row.is_signer:
		return False
	if person.get("user"):
		return row.user == person["user"]
	return not row.user and (row.email or "").lower() == person["email"].lower()


def grant(doc, people: list[dict], actor: Actor) -> list:
	"""Give each validated person (participant_row) their access as a non-signer row, and save. A server flow:
	the caller has already checked the actor may do this. Returns the rows that were added or changed."""
	changed = []
	for person in people:
		row = next((p for p in doc.participants if _same_person(p, person)), None)
		if row is None:
			row = doc.append("participants", {**person, "is_signer": 0})
		elif row.access == person["access"]:
			continue
		row.access = person["access"]
		changed.append(row)
	if changed:
		doc.flags.contract_actor = actor
		doc.save(ignore_permissions=True)
		for row in changed:
			activity.log(doc.name, "Shared", actor, {"with": row.user or row.email, "access": row.access})
	return changed


def _shared_notice(row, doc, sender: str | None) -> list[dict]:
	if row.user:
		return notify.to_staff(row.user, "shared_with_you", doc, sender)
	# Outsiders reach a contract only through a signing link (sent later), so no link here.
	return [notify.email(row.email, "shared_with_you", **notify.contract_data(doc, sender))]


def share(name: str, people: list[dict], actor: Actor) -> dict:
	"""Needs Full (as stored). Shares never carry a role: a role_key is refused as an unknown role."""
	if not isinstance(people, list) or not people:
		frappe.throw(_("people must be a non-empty list."))
	doc = frappe.get_doc(CONTRACT, name)
	if contract_access(doc, actor.user) != "Full":
		frappe.throw(_("Only someone with Full access can share this contract."), frappe.PermissionError)
	# One entry per person (the last wins), so a repeated person gets one row and one notice.
	unique = {p.get("user") or p["email"].lower(): p for p in (participant_row(p, {}) for p in people)}
	rows = grant(doc, list(unique.values()), actor)
	return {"notify": [item for row in rows for item in _shared_notice(row, doc, actor.user)]}
