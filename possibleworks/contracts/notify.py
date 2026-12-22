# Copyright (c) 2026, Possibleworks and contributors
# For license information, please see license.txt

"""NotifyItem builders. Frappe never sends anything itself: replies carry {"notify": [...]} and pw-server delivers them."""

import frappe
from frappe import _
from frappe.utils import get_fullname

from possibleworks.contracts.settings import get_settings
from possibleworks.utils.portal_links import build_portal_url


def _email_of(user: str) -> str:
	return frappe.db.get_value("User", user, "email") or user


def email(to: str, template: str, **data) -> dict:
	return {"channel": "email", "to": to, "template": template, "data": data}


def sms(to: str, template: str, **data) -> dict:
	return {"channel": "sms", "to": to, "template": template, "data": data}


def inapp(user: str, template: str, **data) -> dict:
	"""pw-server matches the in-app recipient by email."""
	return {"channel": "inapp", "to": _email_of(user), "template": template, "data": data}


def contract_url(name: str) -> str | None:
	"""The PossibleWorks app page of a contract (staff only, never a signing link)."""
	base = get_settings().portal_base_url
	return f"{base}/contracts/{name}" if base else None


def contract_data(doc, sender: str | None) -> dict:
	"""The data every contract template shares, without a link."""
	return {"contract_title": doc.title, "sender_name": get_fullname(sender) if sender else None}


def to_staff(user: str, template: str, doc, sender: str | None, **extra) -> list[dict]:
	"""A staff user gets an email and an in-app card, both linking to the contract in the app."""
	data = {**contract_data(doc, sender), "url": contract_url(doc.name), **extra}
	return [email(_email_of(user), template, **data), inapp(user, template, **data)]


def sign_request(doc, row, raw_token: str, sender: str | None, message: str | None = None) -> list[dict]:
	"""A signer's link by email, acked so pw-server can mark it delivered. A staff signer also gets an in-app card to
	the app page. The raw token goes only into the email's url, never into in-app (browser-bound) data."""
	link = build_portal_url(get_settings().portal_base_url, "sign", frappe.defaults.get_global_default("company"),
		raw_token, label="Contract signing link", base_setting="Contract Signing URL")
	if not link:
		frappe.throw(_("Signing links can't be built yet. Set the Contract Signing URL in Possibleworks Settings "
			"and the company's tenant id."))
	data = {**contract_data(doc, sender), "message": message or None}
	items = [{**email(_email_of(row.user) if row.user else row.email, "sign_request", **data, url=link), "ack": {"participant": row.name}}]
	if row.user:
		items.append(inapp(row.user, "sign_request", **data, url=contract_url(doc.name)))
	return items
