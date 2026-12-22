# Copyright (c) 2026, Possibleworks and contributors
# For license information, please see license.txt

"""People on Frappe Contact, in two kinds the patch v1_21 fields mark:
- a staff user's own signing details: the Contact whose user is them, with the name in pw_signing_name (Frappe's
  User.on_update rewrites first/last name from the User, so the signing name can't live there);
- the Contracts address book of outside signers: Contacts with pw_contracts_contact set. Contract Users have no
  Contact read beyond their own (DocPerm "All", if_owner), so these are read and written without permissions, and
  only tagged rows ever are: ERPNext customer, supplier and lead contacts are never shown or changed.
Callers check the Contracts role."""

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


def _set_mobile(doc, mobile: str) -> None:
	"""One primary mobile ("" removes it)."""
	doc.set("phone_nos", [p for p in doc.phone_nos if not p.is_primary_mobile_no and p.phone != mobile])
	if mobile:
		doc.append("phone_nos", {"phone": mobile, "is_primary_mobile_no": 1})


# ---- Signing details (a staff user's own Contact) ----

def _own_contact(user: str) -> str | None:
	"""Theirs by link, else the unlinked Contact with their email (Contact.set_user would link it on its next save)."""
	email = frappe.db.get_value("User", user, "email") or user
	return frappe.db.get_value(CONTACT, {"user": user}, "name") or frappe.db.get_value(
		CONTACT, {"email_id": email, "user": ["is", "not set"]}, "name")


def _signing_row(user: str):
	name = _own_contact(user)
	return name and frappe.db.get_value(CONTACT, name, ["pw_signing_name", "full_name", "designation", "mobile_no"],
		as_dict=True)


def get_signing_details(user: str) -> dict:
	"""The saved details, or the User's name to start from."""
	if row := _signing_row(user):
		return {"full_name": row.pw_signing_name or row.full_name or "", "title": row.designation or "",
			"mobile": row.mobile_no or ""}
	return {"full_name": get_fullname(user), "title": "", "mobile": ""}


def save_signing_details(user: str, full_name, title, mobile) -> dict:
	full_name, title, mobile = _clean(full_name), _clean(title), _clean(mobile)
	if not full_name:
		frappe.throw(_("Enter your name."))
	_require_mobile(mobile)
	name = _own_contact(user)
	if name:
		doc = frappe.get_doc(CONTACT, name)
	else:
		doc = frappe.get_doc({"doctype": CONTACT, "first_name": frappe.db.get_value("User", user, "first_name") or full_name})
		doc.add_email(frappe.db.get_value("User", user, "email") or user, is_primary=1)
	doc.update({"user": user, "pw_signing_name": full_name, "designation": title})
	_set_mobile(doc, mobile)
	doc.save(ignore_permissions=True)  # the user's own Contact; Contract Users need no Contact write right
	return get_signing_details(user)


def staff_prefill(user: str) -> dict:
	"""Signing name and (E.164) mobile from the user's signing details, for their signer rows."""
	row = _signing_row(user)
	if not row:
		return {}
	out = {"full_name": row.pw_signing_name or row.full_name,
		"mobile": row.mobile_no if E164.match(row.mobile_no or "") else None}
	return {k: v for k, v in out.items() if v}


# ---- The shared address book ----

FIELDS = ["name", "full_name", "email_id as email", "mobile_no as mobile", "company_name"]
TAGGED = {"pw_contracts_contact": 1, "user": ["is", "not set"], "email_id": ["is", "set"]}


def search(q: str | None) -> list[dict]:
	q = _clean(q)
	if len(q) < MIN_QUERY:
		return []
	like = ["like", _like(q)]
	return frappe.get_all(CONTACT, filters=TAGGED, fields=FIELDS, order_by="full_name asc", limit_page_length=SEARCH_LIMIT,
		or_filters=[[f, *like] for f in ("full_name", "email_id", "company_name", "mobile_no")])


def save(data: dict) -> str:
	"""Create an address-book contact, or update the one with this email. An untagged Contact with the same email
	(an ERPNext one) is left alone. A blank mobile keeps the saved one unless clear_mobile is sent."""
	full_name, email, mobile = _clean(data.get("full_name")), _clean(data.get("email")), _clean(data.get("mobile"))
	if not full_name:
		frappe.throw(_("Enter a name."))
	if not is_one_email(email):
		frappe.throw(_("Enter one valid email address."))
	_require_mobile(mobile)
	if frappe.db.exists("User", {"email": email}):
		frappe.throw(_("{0} is a staff member. Pick them from the staff list instead.").format(email))
	# shortcut: two saves of a new email at the same moment can make two contacts; add a unique key if that shows up.
	name = frappe.db.get_value(CONTACT, {**TAGGED, "email_id": email}, "name", for_update=True)
	if name:
		doc = frappe.get_doc(CONTACT, name)
	else:
		doc = frappe.get_doc({"doctype": CONTACT, "pw_contracts_contact": 1})
		doc.add_email(email, is_primary=1)
	doc.update({"first_name": full_name, "middle_name": None, "last_name": None})
	if mobile or data.get("clear_mobile"):
		_set_mobile(doc, mobile)
	if "company_name" in data:
		doc.company_name = _clean(data.get("company_name"))
	doc.save(ignore_permissions=True)
	return doc.name
