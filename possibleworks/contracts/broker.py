# Copyright (c) 2026, Possibleworks and contributors
# For license information, please see license.txt

"""Which calls come from the pw-server broker. Notify items carry raw signing links and SMS codes, so only the broker
(which delivers them and never forwards them to a browser) may receive them. Frappe can't tell the broker from a direct
REST call by user or role, so the broker sends a shared secret (site config contracts_broker_secret)."""

import hmac

import frappe
from frappe.utils import orjson_dumps
from frappe.utils.response import json_handler

HEADER = "X-PW-Broker-Secret"
API_PREFIX = "possibleworks.contracts.api."


def is_broker() -> bool:
	"""The request carries the configured secret. No secret configured: nobody is the broker (fail closed)."""
	secret = frappe.conf.get("contracts_broker_secret")
	given = frappe.get_request_header(HEADER) or ""
	return bool(secret) and hmac.compare_digest(given.encode(), str(secret).encode())


def require_broker() -> None:
	if not is_broker():
		frappe.throw(frappe._("Not permitted."), frappe.PermissionError)


def strip_notify(request, response) -> None:
	"""after_request hook: a contracts method's reply keeps its notify items only for the broker."""
	target = f"{request.path} {frappe.form_dict.get('cmd') or ''}"
	if API_PREFIX not in target:
		return
	try:
		stripped = False
		for key in ("message", "data"):  # /api/method and /api/v1 reply in message, /api/v2 in data
			reply = frappe.local.response.get(key)
			if isinstance(reply, dict) and "notify" in reply and not is_broker():
				reply.pop("notify")
				stripped = True
		if stripped:
			frappe.logger("contracts").warning(f"notify withheld from a non-broker call to {request.path}")
			response.set_data(orjson_dumps(frappe.local.response, default=json_handler))
	except Exception:
		# Frappe only logs a failing after_request hook and sends the reply as built, so fail closed here.
		response.status_code = 500
		response.set_data(b'{"message": "Internal error"}')
		raise
