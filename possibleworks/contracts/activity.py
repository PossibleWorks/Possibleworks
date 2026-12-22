# Copyright (c) 2026, Possibleworks and contributors
# For license information, please see license.txt

"""Insert-only contract history. log() is the only writer."""

import json

import frappe
from frappe import _
from frappe.utils import get_datetime, getdate, now_datetime

from possibleworks.contracts.types import Actor

ACTIVITY = "Possibleworks Contract Activity"
# Raw tokens, codes and links must never reach the history.
SECRET_KEYS = ("token", "code", "link", "url", "otp")


def actions() -> list[str]:
	"""The allowed actions: the Select options on the doctype (one source)."""
	return [a for a in frappe.get_meta(ACTIVITY).get_field("action").options.split("\n") if a]


def _clean(value):
	if isinstance(value, dict):
		return {k: _clean(v) for k, v in value.items() if not any(s in str(k).lower() for s in SECRET_KEYS)}
	if isinstance(value, list):
		return [_clean(v) for v in value]
	return value


def _viewed_today(contract: str, who: dict, now) -> bool:
	return bool(frappe.db.exists(ACTIVITY, {
		"possibleworks_contract": contract, "action": "Viewed", **who,
		"occurred_on": [">=", get_datetime(getdate(now))],
	}))


def log(contract: str, action: str, actor: Actor, details: dict | None = None) -> None:
	if action not in actions():
		frappe.throw(_("Unknown activity {0}.").format(action))
	now = now_datetime()
	who = {"participant": actor.participant} if actor.participant else {"user": actor.user}
	if action == "Viewed" and _viewed_today(contract, who, now):
		return
	frappe.get_doc({
		"doctype": ACTIVITY, "possibleworks_contract": contract, "action": action,
		"user": actor.user, "participant": actor.participant, "ip": actor.ip, "user_agent": actor.user_agent,
		"occurred_on": now, "details": json.dumps(_clean(details), default=str) if details else None,
	}).insert(ignore_permissions=True)
