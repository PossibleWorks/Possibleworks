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


def inapp(user: str, template: str, doc, sender: str | None, **data) -> dict:
	"""A chat card in the recipient's chat with whoever acted, else with the contract's owner. pw-server matches both
	by email. The card opens the contract by name."""
	return {"channel": "inapp", "to": _email_of(user), "from": _email_of(sender or doc.owner), "template": template,
		"data": {**data, "contract": doc.name}}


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
	return [email(_email_of(user), template, **data), inapp(user, template, doc, sender, **data)]


def completed(doc, file_url: str | None) -> list[dict]:
	"""contract_completed to the owner and every participant, once per address; each email carries the signed copy
	when there is one. Staff also get an in-app card; outsiders get no link (their signing link is read-only now)."""
	attach = [{"file_url": file_url, "filename": f"{doc.name}.pdf"}] if file_url else []
	items, seen = [], set()
	for user, address in [(doc.owner, None), *((p.user, p.email) for p in doc.participants)]:
		address = _email_of(user) if user else address
		if not address or address in seen:
			continue
		seen.add(address)
		group = to_staff(user, "contract_completed", doc, None) if user else \
			[email(address, "contract_completed", **contract_data(doc, None))]
		for item in group:
			if item["channel"] == "email" and attach:
				item["attachments"] = attach
		items += group
	return items


def withdrawn(doc, rows, sender: str | None, reason: str) -> list[dict]:
	"""contract_withdrawn to each of these signers: staff by email and in-app (to the app page), outsiders by email
	without a link (theirs no longer works)."""
	items = []
	for row in rows:
		items += to_staff(row.user, "contract_withdrawn", doc, sender, reason=reason) if row.user else \
			[email(row.email, "contract_withdrawn", **contract_data(doc, sender), reason=reason)]
	return items


def sign_request(doc, row, raw_token: str, sender: str | None, message: str | None = None,
		template: str = "sign_request") -> list[dict]:
	"""A signer's link by email (sign_request, or sign_reminder), acked so pw-server can mark it delivered. A staff
	signer also gets an in-app card to the app page. The raw token goes only into the email's url, never into in-app
	(browser-bound) data."""
	link = build_portal_url(get_settings().portal_base_url, "sign", frappe.defaults.get_global_default("company"),
		raw_token, label="Contract signing link", base_setting="Contract Signing URL")
	if not link:
		frappe.throw(_("Signing links can't be built yet. Set the Contract Signing URL in Possibleworks Settings "
			"and the company's tenant id."))
	data = {**contract_data(doc, sender), "message": message or None}
	items = [{**email(_email_of(row.user) if row.user else row.email, template, **data, url=link), "ack": {"participant": row.name}}]
	if row.user:
		items.append(inapp(row.user, template, doc, sender, **data, url=contract_url(doc.name)))
	return items
