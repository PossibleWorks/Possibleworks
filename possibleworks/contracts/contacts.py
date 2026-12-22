# Copyright (c) 2026, Possibleworks and contributors
# For license information, please see license.txt

"""People on Frappe Contact: a staff user's own signing details (the Contact whose user is them) and the shared
address book of outside signers. Contract Users have no Contact read beyond their own (DocPerm "All", if_owner), so
the address book is read and written here without permissions, limited to contacts with an email and no linked user
(a linked user's Contact is that person's own details), and only the fields below go out. Callers check the role."""

import frappe
from frappe import _
from frappe.utils import get_fullname

from possibleworks.contracts.listing import _like
from possibleworks.contracts.participants import E164, is_one_email

CONTACT = "Contact"
MIN_QUERY = 2
SEARCH_LIMIT = 20


def _clean(value) -> str:
	return str(value or "").strip()


def _require_mobile(mobile: str) -> None:
	if mobile and not E164.match(mobile):
		frappe.throw(_("Enter the mobile number with its country code, like +919876543210."))


def _set_person(doc, full_name: str, mobile: str | None) -> None:
	"""One name (Contact builds full_name from first/middle/last) and, when given, one primary mobile."""
	doc.update({"first_name": full_name, "middle_name": None, "last_name": None})
	if mobile is not None:
		doc.set("phone_nos", [p for p in doc.phone_nos if not p.is_primary_mobile_no and p.phone != mobile])
		if mobile:
			doc.append("phone_nos", {"phone": mobile, "is_primary_mobile_no": 1})


# ---- Signing details (a staff user's own Contact) ----

def _own_contact(user: str) -> str | None:
	return frappe.db.get_value(CONTACT, {"user": user}, "name")


def get_signing_details(user: str) -> dict:
	"""The saved details, or the User's name to start from."""
	if name := _own_contact(user):
		row = frappe.db.get_value(CONTACT, name, ["full_name", "designation", "mobile_no"], as_dict=True)
		return {"full_name": row.full_name or "", "title": row.designation or "", "mobile": row.mobile_no or ""}
	return {"full_name": get_fullname(user), "title": "", "mobile": ""}


def save_signing_details(user: str, full_name, title, mobile) -> dict:
	full_name, title, mobile = _clean(full_name), _clean(title), _clean(mobile)
	if not full_name:
		frappe.throw(_("Enter your name."))
	_require_mobile(mobile)
	name = _own_contact(user)
	doc = frappe.get_doc(CONTACT, name) if name else frappe.get_doc({"doctype": CONTACT, "user": user})
	if not name:
		doc.add_email(frappe.db.get_value("User", user, "email") or user, is_primary=1)
	_set_person(doc, full_name, mobile)
	doc.designation = title
	doc.save(ignore_permissions=True)  # the user's own Contact; Contract Users need no Contact write right
	return get_signing_details(user)


def staff_prefill(user: str) -> dict:
	"""Name and (E.164) mobile from the user's signing details, for their participant rows."""
	row = frappe.db.get_value(CONTACT, {"user": user}, ["full_name", "mobile_no"], as_dict=True)
	if not row:
		return {}
	out = {"full_name": row.full_name, "mobile": row.mobile_no if E164.match(row.mobile_no or "") else None}
	return {k: v for k, v in out.items() if v}


# ---- The shared address book ----

FIELDS = ["name", "full_name", "email_id as email", "mobile_no as mobile", "company_name"]
SHARED = {"email_id": ["is", "set"], "user": ["is", "not set"]}


def search(q: str | None) -> list[dict]:
	q = _clean(q)
	if len(q) < MIN_QUERY:
		return []
	like = ["like", _like(q)]
	return frappe.get_all(CONTACT, filters=SHARED, fields=FIELDS, order_by="full_name asc", limit_page_length=SEARCH_LIMIT,
		or_filters=[[f, *like] for f in ("full_name", "email_id", "company_name", "mobile_no")])


def save(data: dict) -> str:
	"""Create a contact, or update the one with this email (never a staff user's own)."""
	full_name, email = _clean(data.get("full_name")), _clean(data.get("email"))
	mobile = _clean(data.get("mobile")) if "mobile" in data else None
	if not full_name:
		frappe.throw(_("Enter a name."))
	if not is_one_email(email):
		frappe.throw(_("Enter one valid email address."))
	_require_mobile(mobile)
	# shortcut: two saves of a new email at the same moment can make two contacts; add a unique key if that shows up.
	existing = frappe.db.get_value(CONTACT, {"email_id": email}, ["name", "user"], as_dict=True, for_update=True)
	if (existing and existing.user) or frappe.db.exists("User", {"email": email}):
		frappe.throw(_("{0} is a staff member. Pick them from the staff list instead.").format(email))
	doc = frappe.get_doc(CONTACT, existing.name) if existing else frappe.get_doc({"doctype": CONTACT})
	if not existing:
		doc.add_email(email, is_primary=1)
	_set_person(doc, full_name, mobile)
	if "company_name" in data:
		doc.company_name = _clean(data.get("company_name"))
	doc.save(ignore_permissions=True)
	return doc.name
