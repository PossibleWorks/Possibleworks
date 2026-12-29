# Copyright (c) 2026, Possibleworks and contributors
# For license information, please see license.txt

"""Which calls come from the pw-server broker. Notify items carry raw signing links and SMS codes, so only the broker
(which delivers them and never forwards them to a browser) may receive them. Frappe can't tell the broker from a direct
REST call by user or role, so the broker sends a shared secret (site config contracts_broker_secret)."""

import functools
import hmac

import frappe

HEADER = "X-PW-Broker-Secret"


def is_broker() -> bool:
	"""The request carries the configured secret. No secret configured: nobody is the broker (fail closed)."""
	secret = frappe.conf.get("contracts_broker_secret")
	if not secret or not getattr(frappe.local, "request", None):  # no request (console, job): never the broker
		return False
	given = frappe.get_request_header(HEADER) or ""
	return hmac.compare_digest(given.encode(), str(secret).encode())


def require_broker() -> None:
	if not is_broker():
		frappe.throw(frappe._("Not permitted."), frappe.PermissionError)


def broker_notify(fn):
	"""Decorator for every whitelisted method in contracts/api.py (closest to the function): its reply keeps notify
	only for the broker. At the source, so every route (REST v1/v2, MCP, search_widget, ...) gets the same answer."""

	@functools.wraps(fn)
	def wrapper(*args, **kwargs):
		reply = fn(*args, **kwargs)
		if isinstance(reply, dict) and "notify" in reply and not is_broker():
			reply.pop("notify")
			frappe.logger("contracts").warning(f"notify withheld from a non-broker call to {fn.__name__}")
		return reply

	wrapper.broker_notify = True  # the guard test checks every whitelisted method has it
	return wrapper
