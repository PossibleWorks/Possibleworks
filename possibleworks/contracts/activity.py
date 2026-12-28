# Copyright (c) 2026, Possibleworks and contributors
# For license information, please see license.txt

"""Insert-only contract history. log() is the only writer."""

import json
import re

import frappe
from frappe import _
from frappe.utils import get_datetime, get_fullname, getdate, now_datetime

from possibleworks.contracts.access import ACTIVITY, CONTRACT, PARTICIPANT, require_contract_permission
from possibleworks.contracts.types import Actor

# Raw tokens, codes and links must never reach the history. A key is dropped when it, or any of its
# `_` / `-` separated words, is one of these (so signing_link goes, linked_doctype and postcode stay).
SECRET_WORDS = {"token", "code", "otp", "link", "url", "href", "secret", "password"}


def actions() -> list[str]:
	"""The allowed actions: the Select options on the doctype (one source)."""
	return [a for a in frappe.get_meta(ACTIVITY).get_field("action").options.split("\n") if a]


def _secret(key) -> bool:
	return bool(SECRET_WORDS & set(re.split(r"[_-]", str(key).lower())))


def _clean(value):
	if isinstance(value, dict):
		return {k: _clean(v) for k, v in value.items() if not _secret(k)}
	if isinstance(value, list):
		return [_clean(v) for v in value]
	return value


def _viewed_today(contract: str, who: dict, now) -> bool:
	return bool(frappe.db.exists(ACTIVITY, {
		"possibleworks_contract": contract, "action": "Viewed", **who,
		"occurred_on": [">=", get_datetime(getdate(now))],
	}))


def edited_recently(contract: str, actor: Actor, window) -> bool:
	"""The contract's latest entry is this actor's own "Edited" from within `window` (so another one adds nothing)."""
	last = frappe.db.get_value(ACTIVITY, {"possibleworks_contract": contract}, ["action", "user", "participant", "occurred_on"],
		order_by="occurred_on desc, creation desc", as_dict=True)
	if not last or last.action != "Edited" or now_datetime() - last.occurred_on > window:
		return False
	return last.participant == actor.participant if actor.participant else (not last.participant and last.user == actor.user)


def log(contract: str, action: str, actor: Actor, details: dict | None = None) -> None:
	"""Append one entry. Activity is readable at View, so details must never carry field values (or secrets: see SECRET_WORDS)."""
	if action not in actions():
		frappe.throw(_("Unknown activity {0}.").format(action))
	now = now_datetime()
	who = {"participant": actor.participant} if actor.participant else {"user": actor.user}
	if action == "Viewed" and _viewed_today(contract, who, now):
		return
	entry = frappe.get_doc({
		"doctype": ACTIVITY, "possibleworks_contract": contract, "action": action,
		"user": actor.user, "participant": actor.participant, "ip": actor.ip, "user_agent": actor.user_agent,
		"occurred_on": now, "details": json.dumps(_clean(details), default=str) if details else None,
	})
	entry.flags.via_writer = True
	entry.insert(ignore_permissions=True)


def history(contract: str) -> list[dict]:
	"""Every entry, oldest first, without details (the audit page). No permission check: server flows only."""
	return frappe.get_all(ACTIVITY, filters={"possibleworks_contract": contract},
		fields=["occurred_on", "action", "user", "participant"], order_by="occurred_on asc, creation asc")


def list_activity(name: str, user: str) -> list[dict]:
	"""Newest first; the caller needs read on the contract (rows are filtered by the same rule). People are named here
	(actor_name; with_name for a share), because a reader without a Contracts role can't list staff."""
	require_contract_permission(name, "read", user)
	rows = frappe.get_list(ACTIVITY, filters={"possibleworks_contract": name}, user=user,
		fields=["name", "action", "user", "participant", "occurred_on", "details"],
		order_by="occurred_on desc, creation desc", limit_page_length=0)
	people = frappe.get_all(PARTICIPANT, filters={"parent": name, "parenttype": CONTRACT},
		fields=["name", "full_name", "user", "email"])
	names = {k: p.full_name for p in people if p.full_name for k in (p.name, p.email) if k}
	names.update({p.name: get_fullname(p.user) if p.user else p.email for p in people if p.name not in names})
	name_of = lambda key: names.get(key) or get_fullname(key)
	for r in rows:
		# A signer since removed from the contract has no row left to name them.
		r.actor_name = names.get(r.participant, _("A former signer")) if r.participant else r.user and get_fullname(r.user)
		shared_with = frappe.parse_json(r.details or "{}").get("with")
		r.with_name = shared_with and name_of(shared_with)
	return rows
