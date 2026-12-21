# Copyright (c) 2026, Possibleworks and contributors
# For license information, please see license.txt
"""Contracts methods called through the pw-server broker as the logged-in user.
Thin: check the switch and access, delegate, return. Doc permissions come from hooks."""

import frappe

from possibleworks.contracts import people
from possibleworks.contracts.access import (
	SPACE,
	can_create_contracts,
	is_contract_admin,
	require_contract_admin,
	space_access_many,
)
from possibleworks.contracts.settings import get_settings, require_enabled

DATA_FIELD = "Contract Data Field"
# Fields a browser may set. space_for is fixed once created (children must match their parent).
SPACE_CREATE_FIELDS = ("space_name", "parent_contract_space", "space_for", "members")
SPACE_UPDATE_FIELDS = ("space_name", "parent_contract_space", "members")
DATA_FIELD_FIELDS = ("field_key", "label", "fieldtype", "options", "description")


def _upsert(doctype: str, data: dict, create_fields, update_fields, **defaults) -> str:
	"""Insert or update one doc with only the allowed fields; Frappe checks permissions."""
	if data.get("name"):
		doc = frappe.get_doc(doctype, data["name"])
		doc.update({k: data[k] for k in update_fields if k in data})
		doc.save()
	else:
		doc = frappe.get_doc({"doctype": doctype, **defaults, **{k: data[k] for k in create_fields if k in data}})
		doc.insert()
	return doc.name


def _parse_doc(doc: dict | str) -> dict:
	data = frappe.parse_json(doc)
	if not isinstance(data, dict):
		frappe.throw(frappe._("doc must be an object."))
	return data


def _members(data: dict) -> dict:
	if "members" in data:
		members = data["members"] or []
		if not isinstance(members, list) or not all(isinstance(m, dict) for m in members):
			frappe.throw(frappe._("members must be a list of objects."))
		data["members"] = [{"user": m.get("user"), "access": m.get("access")} for m in members]
	return data


@frappe.whitelist()
def get_contracts_config() -> dict:
	user = frappe.session.user
	enabled = get_settings().enabled
	return {
		"enabled": enabled,
		"is_admin": enabled and is_contract_admin(user),
		"can_create": enabled and can_create_contracts(user),
	}


@frappe.whitelist()
def list_spaces(space_for: str | None = None) -> list[dict]:
	require_enabled()
	rows = frappe.get_list(
		SPACE,
		filters={"space_for": space_for} if space_for else {},
		fields=["name", "space_name", "parent_contract_space", "space_for", "lft", "rgt"],
		order_by="lft asc",
		limit_page_length=0,
	)
	levels = space_access_many(rows, frappe.session.user)
	return [
		{"name": r.name, "space_name": r.space_name, "parent": r.parent_contract_space,
			"space_for": r.space_for, "my_access": levels[r.name]}
		for r in rows
	]


@frappe.whitelist()
def get_space(name: str) -> dict:
	require_enabled()
	doc = frappe.get_doc(SPACE, name)
	doc.check_permission("read")
	return {
		"name": doc.name, "space_name": doc.space_name, "parent": doc.parent_contract_space,
		"space_for": doc.space_for, "members": [{"user": m.user, "access": m.access} for m in doc.members],
	}


@frappe.whitelist()
def save_space(doc: dict | str) -> str:
	require_enabled()
	data = _members(_parse_doc(doc))
	# Every space is a folder that may hold sub-spaces.
	return _upsert(SPACE, data, SPACE_CREATE_FIELDS, SPACE_UPDATE_FIELDS, is_group=1)


@frappe.whitelist()
def list_data_fields() -> list[dict]:
	require_enabled()
	return frappe.get_list(
		DATA_FIELD,
		fields=["name", "field_key", "label", "fieldtype", "options", "description"],
		order_by="label asc",
		limit_page_length=0,
	)


@frappe.whitelist()
def save_data_field(doc: dict | str) -> str:
	require_enabled()
	return _upsert(DATA_FIELD, _parse_doc(doc), DATA_FIELD_FIELDS, DATA_FIELD_FIELDS)


@frappe.whitelist()
def list_contract_people() -> list[dict]:
	require_enabled()
	require_contract_admin()
	return people.list_people()


@frappe.whitelist(methods=["POST"])
def set_contract_role(user: str, role: str | None = None) -> None:
	require_enabled()
	require_contract_admin()
	people.set_role(user, role, frappe.session.user)
